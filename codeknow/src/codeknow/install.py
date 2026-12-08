"""Add (or remove) the codeknow hooks in a Claude Code settings.json. Idempotent."""

from __future__ import annotations

import json
import sys
from pathlib import Path

MARK = "codeknow.hooks"


def hook_command(event: str) -> str:
    py = Path(sys.executable).as_posix()  # forward slashes work in bash, cmd and PowerShell
    return f'"{py}" -m {MARK} {event}'


def settings_path(scope: str, project: Path | None = None) -> Path:
    if scope == "user":
        return Path.home() / ".claude" / "settings.json"
    base = project or Path.cwd()
    return base / ".claude" / ("settings.local.json" if scope == "local" else "settings.json")


def _strip(entries: list) -> list:
    out = []
    for entry in entries or []:
        hooks = [h for h in entry.get("hooks", []) if MARK not in str(h.get("command", ""))]
        if hooks:
            out.append({**entry, "hooks": hooks})
    return out


def install(path: Path, remove: bool = False) -> str:
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError as e:
        raise SystemExit(f"{path} is not valid JSON ({e}); fix it first, nothing was changed")
    hooks = settings.setdefault("hooks", {})
    for event in ("UserPromptSubmit", "Stop"):
        hooks[event] = _strip(hooks.get(event, []))
        if not remove:
            arg = "prompt" if event == "UserPromptSubmit" else "stop"
            hooks[event].append({"hooks": [{"type": "command", "command": hook_command(arg), "timeout": 20}]})
        if not hooks[event]:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return f"{'Removed codeknow hooks from' if remove else 'Installed codeknow hooks in'} {path}"
