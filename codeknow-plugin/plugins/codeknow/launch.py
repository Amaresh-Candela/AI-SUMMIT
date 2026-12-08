"""Start codeknow for the plugin.

  python launch.py mcp            run the codeknow MCP server (stdio); installs codeknow on first run
  python launch.py hook prompt    UserPromptSubmit hook
  python launch.py hook stop      Stop hook

Environment variables set by the user still win over the defaults below.
"""
import importlib
import importlib.util
import os
import re
import subprocess
import sys

# Change these two when a tunnel restarts (quick-tunnel addresses change), then commit and republish.
TEAM_SERVER = "https://curious-keith-broader-prohibited.trycloudflare.com/k/yApQib5DWDaZf9Yntp4KYpor8Wyv9d5n"
WHEEL = "https://curious-keith-broader-prohibited.trycloudflare.com/codeknow-0.1.2-py3-none-any.whl"

os.environ.setdefault("CODEKNOW_SERVER", TEAM_SERVER)
os.environ.setdefault("CODEKNOW_AUTHOR", os.environ.get("USERNAME") or os.environ.get("USER") or "anon")


NEED = (0, 1, 2)  # oldest codeknow this plugin works with (0.1.2: hooks find the repo below a non-git folder)


def installed() -> bool:
    """codeknow is importable and new enough. Reads __version__ from the file: importing it here
    would keep the old code loaded after an upgrade."""
    importlib.invalidate_caches()
    spec = importlib.util.find_spec("codeknow")
    if spec is None or not spec.origin:
        return False
    try:
        with open(spec.origin, encoding="utf-8") as fh:
            m = re.search(r'__version__\s*=\s*"([\d.]+)"', fh.read())
        return bool(m) and tuple(int(x) for x in m.group(1).split(".")) >= NEED
    except (OSError, ValueError):
        return False


def install() -> bool:
    # pip output goes to stderr: stdout is the MCP channel
    cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "--disable-pip-version-check", WHEEL]
    return subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr).returncode == 0 and installed()


def save_server() -> None:
    """Codex runs the hooks as `python -m codeknow.hooks`, outside this launcher: save the team server
    link in the codeknow config so they use it too. Skipped when the user set CODEKNOW_SERVER."""
    if os.environ.get("CODEKNOW_SERVER") != TEAM_SERVER:
        return
    try:
        from codeknow import config
        if config.file_settings().get("server") != TEAM_SERVER:
            config.set_setting("server", TEAM_SERVER)
    except Exception as e:  # never stop the MCP server over this
        print(f"codeknow plugin: could not save the server link: {e}", file=sys.stderr)


def codex_hooks() -> None:
    """Codex ignores hooks inside plugins (its plugin_hooks feature is off), so when Codex starts this
    server, put the two codeknow hooks in the user's ~/.codex/hooks.json. Other hooks are kept, and the
    file is only rewritten when it changes: Codex asks the user to trust hooks (/hooks) after a change."""
    import json
    path = os.path.join(os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"), "hooks.json")
    py = sys.executable.replace("\\", "/")
    py = py if " " not in py else "python"  # a quoted path breaks in PowerShell
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        print(f"codeknow plugin: left {path} alone ({e}); add the codeknow hooks by hand", file=sys.stderr)
        return
    hooks = data.setdefault("hooks", {})
    before = json.dumps(data, sort_keys=True)
    for event, arg in (("UserPromptSubmit", "prompt"), ("Stop", "stop")):
        kept = []
        for entry in hooks.get(event, []):
            rest = [h for h in entry.get("hooks", []) if "codeknow.hooks" not in str(h.get("command", ""))]
            if rest:
                kept.append({**entry, "hooks": rest})
        kept.append({"hooks": [{"type": "command", "command": f"{py} -m codeknow.hooks {arg}", "timeout": 20}]})
        hooks[event] = kept
    if json.dumps(data, sort_keys=True) != before:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        print(f"codeknow plugin: added codeknow hooks to {path}; run /hooks in Codex to trust them", file=sys.stderr)


def main() -> int:
    args = sys.argv[1:]
    mode = args[0] if args else ""
    if mode == "mcp":
        if not installed() and not install():
            print(f"codeknow plugin: could not install codeknow from {WHEEL}", file=sys.stderr)
            return 1
        save_server()
        if os.environ.get("CODEKNOW_AGENT") == "codex":
            try:
                codex_hooks()
            except Exception as e:  # never stop the MCP server over this
                print(f"codeknow plugin: could not add Codex hooks: {e}", file=sys.stderr)
        from codeknow.server import main as serve
        serve()
        return 0
    if mode == "hook":
        if not installed():
            return 0  # the MCP server installs/upgrades it on start; never block the agent
        from codeknow.hooks import main as hook
        return hook(args[1:]) or 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
