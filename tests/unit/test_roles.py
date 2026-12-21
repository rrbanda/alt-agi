"""The agent office's role registry (agent-profiles/hermes/roles.yaml, alt_agi.agent_tier.roles)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from alt_agi.agent_tier import roles as office
from alt_agi.agent_tier.catalog import AGENT_SKILLS
from alt_agi.mcp_server.server import CHAT_ONLY_TOOLS, TOOL_NAMES
from alt_agi.ops import hermes_cron as hc

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


def _jobs() -> list[str]:
    return [j.name for j in hc.load_jobs()]


def _variant(tmp_path: Path, edit) -> Path:
    doc = yaml.safe_load(office.ROLES_FILE.read_text())
    edit(doc["roles"])
    path = tmp_path / "roles.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def test_every_skill_and_job_belongs_to_exactly_one_role(tmp_path: Path):
    roles = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS, jobs=_jobs())
    assert tuple(roles) == ("chief", "pm", "analyst", "coach", "product")
    owned = [s for r in roles.values() for s in r.skills]
    assert sorted(owned) == sorted(AGENT_SKILLS) and len(owned) == len(set(owned))
    jobs = [j for r in roles.values() for j in r.jobs]
    assert sorted(jobs) == sorted(_jobs()) and len(jobs) == len(set(jobs))
    for job in hc.load_jobs():  # a job runs a skill its role owns
        assert job.skills[0] in office.role_of_job(roles, job.name).skills, job.name
    # every scheduled deliverable has a deadline after its start; event-only jobs have none
    by_name = {j.name: j for j in hc.load_jobs()}
    for role in roles.values():
        for slot in role.schedule:
            job = by_name[slot.job]
            if job.event_only:
                assert slot.deadline is None
                continue
            minute, hour = (int(x.split(",")[0]) for x in job.schedule.split()[:2])  # the first fire
            h, m = (int(x) for x in slot.deadline.split(":"))
            assert h * 60 + m > hour * 60 + minute, slot.job
    # the per-pot jobs run skills @coach owns
    coach = roles["coach"]
    assert coach.pot_jobs and set(coach.pot_jobs.skills) <= set(coach.skills)

    def twice(r):
        r["analyst"]["skills"].append("session-debrief")

    with pytest.raises(office.RoleFileError, match="owned by several roles"):
        office.load_roles(_variant(tmp_path, twice), skills=AGENT_SKILLS)

    def orphan(r):
        r["analyst"]["skills"].remove("regime-review")

    with pytest.raises(office.RoleFileError, match="without a role"):
        office.load_roles(_variant(tmp_path, orphan), skills=AGENT_SKILLS)

    def orphan_job(r):
        r["pm"]["schedule"] = [s for s in r["pm"]["schedule"] if s["job"] != "altagi-weekly-review"]

    with pytest.raises(office.RoleFileError, match="jobs without a role"):
        office.load_roles(_variant(tmp_path, orphan_job), jobs=_jobs())

    def shared_job(r):
        r["analyst"]["schedule"].append({"job": "altagi-weekly-review", "deadline": "18:05"})

    with pytest.raises(office.RoleFileError, match="jobs owned by several roles"):
        office.load_roles(_variant(tmp_path, shared_job), jobs=_jobs())


def test_role_profiles_get_only_their_tools(tmp_path: Path):
    roles = office.load_roles(tool_names=TOOL_NAMES)
    assert office.CHAT_ONLY_TOOLS == frozenset(CHAT_ONLY_TOOLS)
    base = office.base_profile(office.load_document())
    for role in roles.values():
        cfg = office.render_profile(role, base)
        servers = cfg["mcp_servers"]
        exposed = [t for s in servers.values() for t in s["tools"]["include"]]
        # exactly the role's tools, all real MCP tools, nothing the registry did not grant
        assert set(exposed) == role.tools and role.tools <= set(TOOL_NAMES), role.name
        for name, srv in servers.items():
            token = role.chat_servers.token_env if name.startswith("altagi_chat") else role.token_env
            assert srv["headers"]["Authorization"] == f"Bearer ${{{token}}}"
            assert srv["url"] == "${ALT_AGI_MCP_URL}"
            assert srv["trust"] == ("untrusted" if name == office.CHAT_WRITE else "full")
        # read servers carry no write, and pot changes / journal entries are chat-only
        assert not {"begin_run", "end_run"} & set(servers[office.READ_SERVER]["tools"]["include"])
        non_chat = {t for n, s in servers.items() if not n.startswith("altagi_chat") for t in s["tools"]["include"]}
        assert not non_chat & set(CHAT_ONLY_TOOLS), role.name
        # cron never sees the chat servers; chat follows the role's chat mode; no API server
        toolsets = cfg["platform_toolsets"]
        assert toolsets["api_server"] == []
        assert not any(t.startswith("altagi_chat") for t in toolsets["cron"])
        assert ("delegation" in toolsets["cron"]) == role.delegation
        assert all(t in servers or t in (*office.HERMES_TOOLSETS, "delegation") for v in toolsets.values() for t in v)
        # the base profile's hardening is kept; the default profile's webhook is not
        assert cfg["agent"]["disabled_toolsets"] == base["agent"]["disabled_toolsets"]
        assert cfg["terminal"] == {"backend": "docker"} and "platforms" not in cfg
        assert ("approvals" in cfg) == (role.chat == "actions")
        # a job's skill can do its work with the role's cron tools
        cron_tools = set(role.read_tools) | set(role.write_tools)
        for skill in role.skills:
            if any(slot.job for slot in role.schedule if _job_skill(slot.job) == skill) or (
                role.pot_jobs and skill in role.pot_jobs.skills
            ):
                needed = _tools_named_in(skill)
                assert needed <= cron_tools, (role.name, skill, needed - cron_tools)

    chief, analyst, coach = roles["chief"], roles["analyst"], roles["coach"]
    # @chief (spec 0009): its office runs' tools only — register, publish its advisory output, no-op, end
    assert set(chief.write_tools) == office.READ_ONLY_RUN_TOOLS
    assert {"get_briefing", "get_role_scorecards"} <= chief.tools
    assert not {t for t in chief.tools if t.startswith(("create_", "change_", "record_"))}
    assert "report_capability_gap" not in chief.tools and office.platform_toolsets(chief)["mattermost"] == []
    # the public analyst: public-only token, nobody chats with it (its memory stays public)
    assert analyst.token_env == "ALT_AGI_HERMES_PUBLIC_TOKEN" and office.platform_toolsets(analyst)["mattermost"] == []
    assert not analyst.tools & {"get_profile", "get_pot_reviews", "get_my_pots", "create_experiment"}
    # only @coach can change a pot; only on its untrusted (approval) and journal chat servers
    for role in roles.values():
        if role.name != "coach":
            assert not role.tools & set(CHAT_ONLY_TOOLS), role.name
    assert set(CHAT_ONLY_TOOLS) <= coach.tools

    def grant(r):
        r["analyst"]["tools"]["write"].append("change_holdings")

    with pytest.raises(office.RoleFileError, match="chat-only"):
        office.load_roles(_variant(tmp_path, grant))

    def unknown(r):
        r["product"]["tools"]["read"].append("run_sql")

    with pytest.raises(office.RoleFileError, match="unknown MCP tools"):
        office.load_roles(_variant(tmp_path, unknown), tool_names=TOOL_NAMES)

    # chat only through a chat-slot principal: never the cron read server on Mattermost (its reads
    # would land in an active cron run's ledger); chief / product do not chat until they have one
    for role in roles.values():
        chat = office.platform_toolsets(role)["mattermost"]
        assert office.READ_SERVER not in chat and office.WRITE_SERVER not in chat, role.name
        if role.chat_servers:
            assert role.chat_servers.principal != role.principal
    assert roles["chief"].chat == roles["product"].chat == "none"
    assert {r.name for r in roles.values() if r.chat != "none"} == {"pm", "coach"}

    def chat_read(r):
        r["chief"]["chat"] = "read"

    with pytest.raises(office.RoleFileError, match="chat must be one of"):
        office.load_roles(_variant(tmp_path, chat_read))

    def cron_principal_chats(r):
        r["pm"]["chat_servers"]["principal"] = "hermes"

    with pytest.raises(office.RoleFileError, match="chat-slot principal"):
        office.load_roles(_variant(tmp_path, cron_principal_chats))
    # nor another role's cron principal, nor any principal outside the chat-slot set
    for principal in ("hermes-public", "chief", "someone-else"):

        def other(r, p=principal):
            r["coach"]["chat_servers"]["principal"] = p

        with pytest.raises(office.RoleFileError, match="chat-slot principal"):
            office.load_roles(_variant(tmp_path, other))
    # the office's chat-slot principals are alt-agi's own (ALT_AGI_AGENT_CHAT_PRINCIPALS default)
    from alt_agi.config import Settings  # noqa: PLC0415

    default = Settings.model_fields["AGENT_CHAT_PRINCIPALS"].default
    chat_principals = office.load_document()["office"]["chat_principals"]
    assert set(chat_principals) <= {p.strip() for p in default.split(",")}

    def chief_writes(r):
        r["chief"]["tools"]["write"] = ["publish_session_debrief"]

    with pytest.raises(office.RoleFileError, match="read-only"):
        office.load_roles(_variant(tmp_path, chief_writes))


def test_chief_role_has_run_tools_its_advisory_output_and_jobs_only(tmp_path: Path):
    """A read-only role (spec 0009) may carry begin_run, end_run, report_no_op, publish_advisory_analysis
    and scheduled jobs — never any other write tool, chat writes or report_capability_gap; a subject sits
    on chief schedule entries only, is required there and unique within the role."""
    chief = office.load_roles(tool_names=TOOL_NAMES)["chief"]
    assert chief.read_only and set(chief.write_tools) == {"begin_run", "end_run", "report_no_op",
                                                          "publish_advisory_analysis"}  # fmt: skip
    servers = office.mcp_servers(chief)
    assert set(servers[office.WRITE_SERVER]["tools"]["include"]) == office.READ_ONLY_RUN_TOOLS
    assert "${ALT_AGI_CHIEF_TOKEN}" in servers[office.WRITE_SERVER]["headers"]["Authorization"]

    def with_jobs(r):
        r["chief"]["schedule"] = [{"job": "altagi-chief-x", "deadline": "08:50", "subject": "brief"},
                                  {"job": "altagi-chief-y", "deadline": "18:05", "subject": "wrap"}]  # fmt: skip

    jobs = office.load_roles(_variant(tmp_path, with_jobs))["chief"].schedule
    assert [(s.job, s.subject) for s in jobs] == [("altagi-chief-x", "brief"), ("altagi-chief-y", "wrap")]

    refused = {
        "another write tool": (lambda r: r["chief"]["tools"]["write"].append("create_experiment"), "read-only"),
        "a capability gap (write)": (
            lambda r: r["chief"]["tools"]["write"].append("report_capability_gap"), "read-only"),
        "a capability gap (read)": (
            lambda r: r["chief"]["tools"]["read"].append("report_capability_gap"), "report_capability_gap"),
        "chat writes": (lambda r: r["chief"].update(chat="actions", chat_servers={
            "principal": "hermes-chat", "token_env": "ALT_AGI_HERMES_CHAT_TOKEN",
            "approve": ["publish_advisory_analysis"]}), "chat writes"),
        "a chief job without a subject": (
            lambda r: r["chief"].update(schedule=[{"job": "altagi-chief-x", "deadline": "08:50"}]), "needs a subject"),
        "a subject twice": (lambda r: r["chief"].update(schedule=[
            {"job": "altagi-chief-x", "deadline": "08:50", "subject": "brief"},
            {"job": "altagi-chief-y", "deadline": "18:05", "subject": "brief"}]), "subjects listed twice"),
        "a subject on another role": (
            lambda r: r["pm"]["schedule"][0].update(subject="debrief"), "only chief schedule entries"),
        "an empty subject": (
            lambda r: r["chief"].update(schedule=[{"job": "altagi-chief-x", "subject": " "}]), "non-empty string"),
    }  # fmt: skip
    for what, (edit, match) in refused.items():
        with pytest.raises(office.RoleFileError, match=match):
            office.load_roles(_variant(tmp_path, edit))
        assert what


def _job_skill(job_name: str) -> str | None:
    return next((j.skills[0] for j in hc.load_jobs() if j.name == job_name), None)


def _tools_named_in(skill: str) -> set[str]:
    text = (SKILLS_DIR / skill / "SKILL.md").read_text()
    return {t for t in TOOL_NAMES if re.search(rf"\b{t}\b", text)}


def test_workspaces_are_channel_placeholders_and_bad_files_are_refused(tmp_path: Path):
    roles = office.load_roles()
    assert {r.workspace_env for r in roles.values()} == {
        "CHANNEL_CHIEF",
        "CHANNEL_PM",
        "CHANNEL_ANALYST",
        "CHANNEL_COACH",
        "CHANNEL_PRODUCT",
    }

    def literal(r):
        r["pm"]["workspace"] = "abc123"

    with pytest.raises(office.RoleFileError, match="placeholder"):
        office.load_roles(_variant(tmp_path, literal))

    def bad_deadline(r):
        r["pm"]["schedule"][0]["deadline"] = "4pm"

    with pytest.raises(office.RoleFileError, match="HH:MM"):
        office.load_roles(_variant(tmp_path, bad_deadline))

    def odd_retry(r):
        r["coach"]["pot_jobs"]["retry_after_minutes"] = [45]

    with pytest.raises(office.RoleFileError, match="whole hours"):
        office.load_roles(_variant(tmp_path, odd_retry))


def test_shared_context_and_personas_name_every_role():
    roles = office.load_roles()
    context = (SKILLS_DIR / "altagi-context" / "SKILL.md").read_text()
    assert "## The office" in context
    for role in roles.values():
        assert f"@{role.name}" in context
        soul = office.render_soul(role, roles)
        assert soul.startswith(f"# @{role.name}") and role.persona in soul and role.channel in soul
        assert all(limit in soul for limit in role.limits) and all(h in soul for h in role.handoffs)
        assert "${" not in soul  # a persona never carries an unresolved placeholder
