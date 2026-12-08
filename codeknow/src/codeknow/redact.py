"""Remove secrets and long code blocks from note text before it is stored."""

from __future__ import annotations

import re

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),                                  # AWS access key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),                       # GitHub tokens
    re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}"),                    # Slack tokens
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),                            # OpenAI/Anthropic style keys
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),                            # Google API key
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
    re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token|access[_-]?key)\b(\s*[:=]\s*)(['\"]?)[^\s'\",;]{6,}\3"),
]
MAX_CODE_LINES = 6


def _secret_sub(m: re.Match) -> str:
    if m.re is SECRET_PATTERNS[-1]:
        return f"{m.group(1)}{m.group(2)}[REDACTED]"
    return "[REDACTED]"


def redact(text: str) -> tuple[str, int]:
    """Returns (clean_text, number_of_changes)."""
    count = 0

    def code(m: re.Match) -> str:
        nonlocal count
        body = m.group(0)
        if body.count("\n") - 1 > MAX_CODE_LINES:
            count += 1
            return "[code block omitted: read the code instead]"
        return body

    text = re.sub(r"```[\s\S]*?```", code, text)
    for p in SECRET_PATTERNS:
        text, n = p.subn(_secret_sub, text)
        count += n
    return text, count


def redact_value(v):
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, list):
        out, total = [], 0
        for x in v:
            y, n = redact_value(x)
            out.append(y)
            total += n
        return out, total
    if isinstance(v, dict):
        out, total = {}, 0
        for k, x in v.items():
            y, n = redact_value(x)
            out[k] = y
            total += n
        return out, total
    return v, 0
