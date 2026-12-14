from __future__ import annotations

import re
from typing import Any

# Common secret patterns (conservative v1)
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-[a-zA-Z0-9]{20,}", re.I), "[REDACTED:openai_key]"),
    (re.compile(r"sk-ant-[a-zA-Z0-9\-_]{20,}", re.I), "[REDACTED:anthropic_key]"),
    (re.compile(r"(?i)(api[_-]?key|authorization|bearer)\s*[:=]\s*['\"]?[\w\-./+=]{8,}", re.I), "[REDACTED:secret]"),
    (re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+ PRIVATE KEY-----"), "[REDACTED:private_key]"),
]

ENV_SECRET_NAMES = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "CURSOR_API_KEY",
    }
)


def redact_string(text: str) -> str:
    out = text
    for pat, repl in _PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_value(value: Any, known_secrets: frozenset[str] | None = None) -> Any:
    secrets = known_secrets or frozenset()
    if isinstance(value, str):
        s = value
        for secret in secrets:
            if secret and len(secret) >= 8 and secret in s:
                s = s.replace(secret, "[REDACTED:env]")
        return redact_string(s)
    if isinstance(value, dict):
        if "blob" in value and len(value) == 1:
            return value
        return {k: redact_value(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v, secrets) for v in value]
    return value


def collect_env_secrets() -> frozenset[str]:
    import os

    found: set[str] = set()
    for name in ENV_SECRET_NAMES:
        v = os.environ.get(name)
        if v:
            found.add(v)
    return frozenset(found)
