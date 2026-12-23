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
    assert tuple(roles) == ("chief", "pm", "analyst", "coach", "product", "quant")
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
    assert "report_capability_gap" not in chief.tools
    assert office.platform_toolsets(chief)["mattermost"] == [office.CHAT_READ, *office.HERMES_TOOLSETS]
    # the public analyst: public-only token, nobody chats with it (its memory stays public)
    assert analyst.token_env == "ALT_AGI_HERMES_PUBLIC_TOKEN" and office.platform_toolsets(analyst)["mattermost"] == []
    assert not analyst.tools & {"get_profile", "get_pot_reviews", "get_my_pots", "create_experiment"}
    # only @coach can change a pot and only @quant writes lab intake / specs (spec 0017); both only on their
    # untrusted (approval) and journal chat servers
    lab_chat = {"lab_save_idea", "lab_refine_idea", "lab_submit_spec"}
    pot_chat = set(CHAT_ONLY_TOOLS) - lab_chat
    for role in roles.values():
        if role.name != "coach":
            assert not role.tools & pot_chat, role.name
        if role.name != "quant":
            assert not role.tools & lab_chat, role.name
    assert pot_chat <= coach.tools and lab_chat <= roles["quant"].tools

    def grant(r):
        r["analyst"]["tools"]["write"].append("change_holdings")

    with pytest.raises(office.RoleFileError, match="chat-only"):
        office.load_roles(_variant(tmp_path, grant))

    def unknown(r):
        r["product"]["tools"]["read"].append("run_sql")

    with pytest.raises(office.RoleFileError, match="unknown MCP tools"):
        office.load_roles(_variant(tmp_path, unknown), tool_names=TOOL_NAMES)

    # chat never through the cron read server on Mattermost (its reads would land in an active cron
    # run's ledger): pm / coach chat through the chat-slot principal, chief / product through their own
    # chat reader (spec 0011)
    for role in roles.values():
        chat = office.platform_toolsets(role)["mattermost"]
        assert office.READ_SERVER not in chat and office.WRITE_SERVER not in chat, role.name
        if role.chat_servers:
            assert role.chat_servers.principal != role.principal
    assert roles["chief"].chat == roles["product"].chat == "read"
    assert {r.name for r in roles.values() if r.chat == "actions"} == {"pm", "coach", "quant"}

    def chat_typo(r):
        r["chief"]["chat"] = "write"

    with pytest.raises(office.RoleFileError, match="chat must be one of"):
        office.load_roles(_variant(tmp_path, chat_typo))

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


_RUN_OR_WRITE = {*office.RUN_TOOLS, *office.READ_ONLY_RUN_TOOLS, *CHAT_ONLY_TOOLS, "report_capability_gap",
                 "publish_session_debrief", "publish_execution_analysis", "create_experiment",
                 "publish_experiment_result"}  # fmt: skip


def test_read_chat_roles_get_one_read_server_and_no_approvals():
    """Spec 0011: chief and product chat `read` — one trusted read server under their own chat reader's token
    (the role's read tools, chief plus its chat_servers.read), no run or write tool, no approvals; the cron
    servers and toolsets stay as they were; pm / coach / analyst are unchanged."""
    roles = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS, jobs=_jobs())
    base = office.base_profile(office.load_document())
    chat_tokens = {"chief": "ALT_AGI_CHIEF_CHAT_TOKEN", "product": "ALT_AGI_PRODUCT_CHAT_TOKEN"}
    extra = {"chief": ("get_my_pots", "get_person_overview", "get_pot_reviews"), "product": ()}
    for name, token_env in chat_tokens.items():
        role = roles[name]
        cfg = office.render_profile(role, base)
        servers, toolsets = cfg["mcp_servers"], cfg["platform_toolsets"]
        assert toolsets["mattermost"] == ["altagi_chat", "memory", "skills", "session_search"], name
        chat = servers["altagi_chat"]
        assert chat["tools"]["include"] == [*role.read_tools, *extra[name]], name
        assert chat["headers"]["Authorization"] == f"Bearer ${{{token_env}}}" and chat["trust"] == "full"
        assert not set(chat["tools"]["include"]) & _RUN_OR_WRITE, name
        assert set(servers) == {"altagi", "altagi_write", "altagi_chat"} and "approvals" not in cfg, name
        # the cron servers and toolsets are the role's own, under its cron token
        assert servers["altagi"]["tools"]["include"] == list(role.read_tools)
        assert servers["altagi_write"]["tools"]["include"] == list(role.write_tools)
        assert {s["headers"]["Authorization"] for n, s in servers.items() if n != "altagi_chat"} == {
            f"Bearer ${{{role.token_env}}}"
        }
        assert toolsets["cron"] == ["altagi", "altagi_write", *office.HERMES_TOOLSETS, *(
            ["delegation"] if role.delegation else [])]  # fmt: skip
        envs = office.profile_envs(role)
        assert token_env in envs and "MATTERMOST_APPROVERS" not in envs, name
        soul = office.render_soul(role, roles)
        assert "In chat you answer the owner from alt-agi records, read-only" in soul
        assert ("follow the `chief-desk` skill" in soul) == (name == "chief")
    assert roles["chief"].chat_skills == ("chief-desk",) and roles["product"].chat_skills == ()
    assert "record nothing" in " ".join(roles["product"].limits)
    # pm / coach: their chat-slot servers, approvals and envs as before; analyst: never chats
    for name in ("pm", "coach"):
        role = roles[name]
        cfg = office.render_profile(role, base)
        assert role.chat == "actions" and role.chat_servers.principal == "hermes-chat" and not role.chat_skills
        assert cfg["platform_toolsets"]["mattermost"] == ["altagi_chat", "altagi_chat_write", "altagi_chat_journal",
                                                           *office.HERMES_TOOLSETS]  # fmt: skip
        assert cfg["mcp_servers"]["altagi_chat"]["tools"]["include"] == [*role.read_tools, "begin_run", "end_run"]
        assert cfg["approvals"] == {"approvers": "${MATTERMOST_APPROVERS}", "approvers_only": True}
        assert {"ALT_AGI_HERMES_CHAT_TOKEN", "MATTERMOST_APPROVERS"} <= set(office.profile_envs(role))
        assert "In chat you answer" not in office.render_soul(role, roles)
    analyst = roles["analyst"]
    assert analyst.chat == "none" and office.platform_toolsets(analyst)["mattermost"] == []
    assert set(office.mcp_servers(analyst)) == {"altagi", "altagi_write"}
    assert office.profile_envs(analyst) == sorted(
        {"ALT_AGI_HERMES_PUBLIC_TOKEN", "CHANNEL_ANALYST", "ALT_AGI_MCP_URL", "API_SERVER_KEY"}
    )
    # the office's lists mirror alt-agi's settings
    from alt_agi.config import Settings  # noqa: PLC0415

    def default(field: str) -> set[str]:
        return {p.strip() for p in Settings.model_fields[field].default.split(",")}

    doc = office.load_document()["office"]
    assert set(doc["chat_reader_principals"]) <= default("CHAT_READER_PRINCIPALS")
    assert set(doc["public_principals"]) <= default("AGENT_PUBLIC_PRINCIPALS")
    assert set(office.DEFAULT_CHAT_READER_PRINCIPALS) == default("CHAT_READER_PRINCIPALS")
    assert set(office.DEFAULT_PUBLIC_PRINCIPALS) == default("AGENT_PUBLIC_PRINCIPALS")


def test_read_chat_validator_rules(tmp_path: Path):
    def chief_chat(**servers):
        return lambda r: r["chief"].update(chat="read", chat_servers={
            "principal": "chief-chat", "token_env": "ALT_AGI_CHIEF_CHAT_TOKEN", **servers})  # fmt: skip

    refused = {
        "read with approve": (chief_chat(approve=["publish_advisory_analysis"]), "no chat writes"),
        "read with journal": (chief_chat(journal=["record_note"]), "no chat writes"),
        "a principal outside the readers": (chief_chat(principal="someone-else"), "needs a chat reader"),
        "a cron principal": (chief_chat(principal="hermes"), "needs a chat reader"),
        "the chief cron principal": (chief_chat(principal="chief"), "needs a chat reader"),
        "a chat-slot principal": (chief_chat(principal="hermes-chat", token_env="ALT_AGI_X"), "needs a chat reader"),
        "a reader shared by two roles": (
            lambda r: r["product"]["chat_servers"].update(principal="chief-chat"), "shared with"),
        "a chat token env shared by two roles": (
            lambda r: r["product"]["chat_servers"].update(token_env="ALT_AGI_CHIEF_CHAT_TOKEN"), "shared with"),
        "a chat token env = its cron token env": (chief_chat(token_env="ALT_AGI_CHIEF_TOKEN"), "cron token_env"),
        "a chat token env = another cron token env": (
            chief_chat(token_env="ALT_AGI_HERMES_TOKEN"), "cron token_env"),
        "a chat reader under actions": (
            lambda r: r["pm"]["chat_servers"].update(principal="product-chat"), "chat-slot principal"),
        "chat read with a write tool": (chief_chat(read=["create_experiment"]), "write / run tools"),
        "chat read with a run tool": (chief_chat(read=["begin_run"]), "write / run tools"),
        "chat read with a chat-only tool": (chief_chat(read=["record_note"]), "write / run tools"),
        "chat read with the capability gap": (
            lambda r: r["product"]["chat_servers"].update(read=["report_capability_gap"]), "write / run tools"),
        "chat read repeating a read tool": (chief_chat(read=["get_briefing"]), "repeats"),
        "chat read on an actions role": (
            lambda r: r["pm"]["chat_servers"].update(read=["get_my_pots"]), "only with chat `read`"),
        "a public cron principal chatting read": (lambda r: (
            r["analyst"].update(chat="read", chat_servers=r["product"].pop("chat_servers")),
            r["product"].update(chat="none")), "public-only"),
        "a public cron principal chatting actions": (lambda r: r["analyst"].update(chat="actions", chat_servers={
            "principal": "hermes-chat", "token_env": "ALT_AGI_HERMES_CHAT_TOKEN",
            "approve": ["publish_advisory_analysis"]}), "public-only"),
        "chat_skills on a non-read role": (lambda r: r["pm"].update(chat_skills=["pm-desk"]), "only with chat `read`"),
        "a chat skill owned twice": (
            lambda r: r["product"].update(chat_skills=["chief-desk"]), "owned by several roles"),
        "a chat skill that is a run skill": (
            lambda r: r["chief"].update(chat_skills=["chief-brief"]), "never run skills"),
        "read without chat_servers": (lambda r: r["chief"].pop("chat_servers"), "chat_servers is required"),
        "a read-only role with chat actions": (lambda r: r["chief"].update(chat="actions", chat_servers={
            "principal": "hermes-chat", "token_env": "ALT_AGI_HERMES_CHAT_TOKEN"}), "chat writes"),
    }  # fmt: skip
    for what, (edit, match) in refused.items():
        with pytest.raises(office.RoleFileError, match=match):
            office.load_roles(_variant(tmp_path, edit), tool_names=TOOL_NAMES)
        assert what
    with pytest.raises(office.RoleFileError, match="unknown MCP tools"):
        office.load_roles(_variant(tmp_path, chief_chat(read=["run_sql"])), tool_names=TOOL_NAMES)
    # a chat reader under actions is refused even when the office also lists it as a chat-slot principal
    doc = yaml.safe_load(office.ROLES_FILE.read_text())
    doc["office"]["chat_principals"] = ["hermes-chat", "product-chat"]
    doc["roles"]["product"].update(chat="none")
    doc["roles"]["product"].pop("chat_servers")
    doc["roles"]["pm"]["chat_servers"]["principal"] = "product-chat"
    (both := tmp_path / "both.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    with pytest.raises(office.RoleFileError, match="chat-slot principal"):
        office.load_roles(both)
    # a chat skill that is in AGENT_SKILLS (owned by no role's `skills`) is refused when skills= is given
    with pytest.raises(office.RoleFileError, match="never alt-agi run skills"):
        office.load_roles(skills=[*AGENT_SKILLS, "chief-desk"])
    # chief (read-only) passes with chat `read`; chief-desk is not an alt-agi skill
    chief = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS)["chief"]
    assert chief.read_only and chief.chat == "read" and "chief-desk" not in AGENT_SKILLS


def test_workspaces_are_channel_placeholders_and_bad_files_are_refused(tmp_path: Path):
    roles = office.load_roles()
    assert {r.workspace_env for r in roles.values()} == {
        "CHANNEL_CHIEF",
        "CHANNEL_PM",
        "CHANNEL_ANALYST",
        "CHANNEL_COACH",
        "CHANNEL_PRODUCT",
        "CHANNEL_QUANT",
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


def test_every_role_profile_needs_the_gateway_api_key(tmp_path: Path):
    """Spec 0013: Hermes' per-profile API authenticates with the profile's own API_SERVER_KEY, so every role
    lists it in its profile env and the exported header names it (Hermes reads it; it's no ${VAR})."""
    roles = office.load_roles()
    assert roles and all("API_SERVER_KEY" in office.profile_envs(role) for role in roles.values())
    names = office.export_role_profiles(tmp_path, tool_names=TOOL_NAMES)
    for name in names:
        header = "".join(line for line in (tmp_path / name / "config.yaml").read_text().splitlines(True)
                         if line.startswith("#"))  # fmt: skip
        assert "API_SERVER_KEY" in header and "Hermes reads itself" in header, name
        assert "${API_SERVER_KEY}" not in (tmp_path / name / "config.yaml").read_text(), name


def test_pm_and_product_answer_in_their_own_channel_without_a_mention():
    """Spec 0014: pm (#trading) and product (#product) answer without a mention in their own channel only;
    require_mention stays on and allowed_channels is unchanged; chief, analyst and coach get no free channel."""
    roles = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS, jobs=_jobs())
    base = office.base_profile(office.load_document())
    for name in ("pm", "product"):
        block = office.render_profile(roles[name], base)["mattermost"]
        own = f"${{CHANNEL_{name.upper()}}}"
        assert block["free_response_channels"] == [own], name
        assert block["require_mention"] == "true" and block["allowed_channels"] == [own], name
    for name in ("chief", "analyst", "coach"):
        block = office.render_profile(roles[name], base).get("mattermost") or {}
        assert "free_response_channels" not in block, name


def test_quant_role_owns_lab_and_chats_with_approvals():
    """Spec 0017: @quant works in #lab, owns the lab chat skills and the report, chats `actions` on the chat
    principal; the spec submission is behind Hermes' approval (untrusted server), intake records are journal
    entries, and neither ever reaches a cron server. @analyst owns the public research."""
    roles = office.load_roles(tool_names=TOOL_NAMES, skills=AGENT_SKILLS, jobs=_jobs())
    quant = roles["quant"]
    assert quant.channel == "#lab" and quant.workspace_env == "CHANNEL_QUANT" and quant.chat == "actions"
    assert set(quant.skills) == {"strategy-intake", "strategy-spec", "strategy-report"}
    assert "strategy-research" in roles["analyst"].skills and roles["analyst"].principal == "hermes-public"
    assert quant.chat_servers.principal == "hermes-chat" and quant.principal == "hermes"
    cfg = office.render_profile(quant, office.base_profile(office.load_document()))
    servers = cfg["mcp_servers"]
    assert servers[office.CHAT_WRITE]["trust"] == "untrusted"
    assert servers[office.CHAT_WRITE]["tools"]["include"] == ["lab_submit_spec"]
    assert set(servers[office.CHAT_JOURNAL]["tools"]["include"]) == {"lab_save_idea", "lab_refine_idea"}
    cron_tools = {t for n, s in servers.items() if not n.startswith("altagi_chat") for t in s["tools"]["include"]}
    assert not cron_tools & {"lab_submit_spec", "lab_save_idea", "lab_refine_idea"}
    assert "approvals" in cfg and "MATTERMOST_APPROVERS" in office.profile_envs(quant)
