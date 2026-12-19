"""Never log a token: GitHub App / PAT tokens, Bearer headers, credentials in URLs, private keys."""

from __future__ import annotations

import re

_PATTERNS = (
    re.compile(r"ghs_[A-Za-z0-9]{10,}"),
    re.compile(r"gh[opur]_[A-Za-z0-9]{10,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{10,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)(x-access-token|token|password)[:=][^@\s\"']{6,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text
