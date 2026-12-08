"""Settings: environment variable first, then ~/.codeknow/config.json, then the default.

The config file lets the MCP server and the agent hooks (which run with different environments)
share one setting, e.g.  codeknow config set server http://host:8765/k/<secret>
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# config-file key -> environment variable
KEYS = {
    "server": "CODEKNOW_SERVER",
    "ollama_url": "CODEKNOW_OLLAMA_URL",
    "embed_model": "CODEKNOW_EMBED_MODEL",
    "min_similarity": "CODEKNOW_MIN_SIMILARITY",
    "budget_chars": "CODEKNOW_BUDGET_CHARS",
    "capture": "CODEKNOW_CAPTURE",
    "author": "CODEKNOW_AUTHOR",
}


def data_dir() -> Path:
    p = Path(os.environ.get("CODEKNOW_HOME", str(Path.home() / ".codeknow")))
    p.mkdir(parents=True, exist_ok=True)
    return p


def config_file() -> Path:
    return data_dir() / "config.json"


def file_settings() -> dict:
    try:
        return json.loads(config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_setting(key: str, value: str | None) -> None:
    if key not in KEYS:
        raise KeyError(f"unknown setting {key!r}; use one of {', '.join(KEYS)}")
    s = file_settings()
    if value is None:
        s.pop(key, None)
    else:
        s[key] = value
    config_file().write_text(json.dumps(s, indent=2), encoding="utf-8")


def get(key: str, default: str | None = None) -> str | None:
    env = os.environ.get(KEYS[key])
    if env is not None and env.strip():
        return env.strip()
    v = file_settings().get(key)
    return str(v).strip() if v not in (None, "") else default


def db_path() -> Path:
    return Path(os.environ.get("CODEKNOW_DB", str(data_dir() / "knowledge.db")))


def ollama_url() -> str:
    return get("ollama_url", "http://localhost:11434").rstrip("/")


def embed_model() -> str:
    return get("embed_model", "nomic-embed-text-v2-moe:latest")


def min_similarity() -> float:
    """Cosine similarity a note needs to be injected (when no exact symbol/error match).
    Calibrated on nomic-embed-text-v2-moe: related questions 0.30-0.67, unrelated <= 0.28."""
    return float(get("min_similarity", "0.33"))


def server_url() -> str | None:
    """Team server link (http://host:port/k/<secret>). Unset = local database only."""
    v = get("server")
    return v.rstrip("/") if v else None


def budget_chars() -> int:
    """Upper bound on the size of one injected note (~4 chars per token)."""
    return int(get("budget_chars", "6000"))


def capture_mode() -> str:
    """Stop hook: 'ask' = ask the agent to save cards for code it fully read; 'off' = never."""
    return (get("capture", "ask") or "ask").lower()
