"""Skills registry API — repository metadata endpoint only.

NOTE: This endpoint is NOT the runtime skill discovery interface.
Hermes provides native skill discovery via its own /v1/skills endpoint
(GET http://<hermes-host>:8642/v1/skills) when skills.external_dirs points
at this repository's skills/ directory.

This endpoint serves repository metadata for tooling and documentation.
Do not build agent invocation workflows on top of this endpoint.
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/v1/skills", tags=["skills"])

_SKILLS_DIR = Path(__file__).parent.parent.parent / "skills"

# Agent-tier skills (advisory, off the order path) — same set as agent_tier.service.AGENT_SKILLS.
_SKILL_NAMES = [
    "session-debrief",
    "regime-review",
    "catalyst-review",
    "pipeline-audit",
    "portfolio-analysis",
    "execution-analysis",
    "performance-evaluation",
    "strategy-optimization",
    "quantitative-research",
]


def _load_skill(name: str) -> dict:
    skill_dir = _SKILLS_DIR / name
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        raise FileNotFoundError(f"SKILL.md not found for {name}")
    content = skill_md.read_text()
    # Parse frontmatter
    metadata: dict = {"name": name}
    if content.startswith("---"):
        end = content.find("---", 3)
        if end > 0:
            fm = content[3:end].strip()
            for line in fm.splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    metadata[k.strip()] = v.strip()
    return {"name": name, "metadata": metadata, "skill_md": content}


@router.get("")
async def list_skills() -> dict:
    skills = []
    for name in _SKILL_NAMES:
        try:
            s = _load_skill(name)
            skills.append({"name": s["name"], "version": s["metadata"].get("version", "unknown")})
        except FileNotFoundError:
            skills.append({"name": name, "version": "missing"})
    return {"skills": skills, "count": len(skills)}


@router.get("/{name}")
async def get_skill(name: str) -> dict:
    if name not in _SKILL_NAMES:
        raise HTTPException(status_code=404, detail=f"Skill {name!r} not registered")
    try:
        return _load_skill(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"SKILL.md not found for {name!r}")
