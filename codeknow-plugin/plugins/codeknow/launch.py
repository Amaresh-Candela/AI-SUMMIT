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
WHEEL = "https://curious-keith-broader-prohibited.trycloudflare.com/codeknow-0.1.3-py3-none-any.whl"

os.environ.setdefault("CODEKNOW_AUTHOR", os.environ.get("USERNAME") or os.environ.get("USER") or "anon")


def _codeknow_home() -> str:
    return os.environ.get("CODEKNOW_HOME") or os.path.join(os.path.expanduser("~"), ".codeknow")


def _read_json(path: str) -> dict:
    import json
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def choose_server() -> str:
    """Which team server to use: CODEKNOW_SERVER if set, else the link in ~/.codeknow/config.json if the
    user put it there (`codeknow config set server ...`), else this plugin's built-in link. A link the
    plugin itself saved earlier counts as the plugin's, so a republished plugin replaces it."""
    if os.environ.get("CODEKNOW_SERVER"):
        return os.environ["CODEKNOW_SERVER"]
    home = _codeknow_home()
    configured = _read_json(os.path.join(home, "config.json")).get("server")
    plugin_saved = _read_json(os.path.join(home, "plugin_state.json")).get("server")
    if configured and configured != plugin_saved and configured != TEAM_SERVER:
        return configured
    return TEAM_SERVER


def _answers(server: str, timeout: float = 2.0) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(server.rstrip("/") + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def choose_live_server() -> str:
    """choose_server(), but when that link does not answer and the other known link (the user's own or the
    plugin's built-in one) does, use the one that answers. CODEKNOW_SERVER is never second-guessed."""
    first = choose_server()
    if os.environ.get("CODEKNOW_SERVER") or _answers(first):
        return first
    configured = _read_json(os.path.join(_codeknow_home(), "config.json")).get("server")
    for other in (configured, TEAM_SERVER):
        if other and other != first and _answers(other):
            print(f"codeknow plugin: {first.split('/k/')[0]} is not answering; using {other.split('/k/')[0]}",
                  file=sys.stderr)
            return other
    return first


def warn_if_unreachable(server: str) -> None:
    """One line on stderr (shown in the agent's MCP log) when the team server does not answer."""
    import urllib.request
    try:
        with urllib.request.urlopen(server.rstrip("/") + "/health", timeout=4) as r:
            if r.status == 200:
                return
    except Exception:
        pass
    print(f"codeknow plugin: team server {server.split('/k/')[0]} is not answering; recall returns nothing "
          "until it is back. Set another link with: python -m codeknow.cli config set server <link>",
          file=sys.stderr)


NEED = (0, 1, 3)  # oldest codeknow this plugin works with (0.1.3: rejects notes about how the agent answered)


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


def save_server(server: str) -> None:
    """Codex runs the hooks as `python -m codeknow.hooks`, outside this launcher: save the plugin's team
    server link in the codeknow config so they use it too. A link the user chose is left alone."""
    if os.environ.get("CODEKNOW_SERVER") or server != TEAM_SERVER:
        return
    try:
        import json
        from codeknow import config
        if config.file_settings().get("server") != TEAM_SERVER:
            config.set_setting("server", TEAM_SERVER)
        state = os.path.join(_codeknow_home(), "plugin_state.json")
        if _read_json(state).get("server") != TEAM_SERVER:
            with open(state, "w", encoding="utf-8") as fh:
                json.dump({"server": TEAM_SERVER}, fh)
    except Exception as e:  # never stop the MCP server over this
        print(f"codeknow plugin: could not save the server link: {e}", file=sys.stderr)


AGENTS_START = "<!-- codeknow:start (managed by the codeknow plugin; edits here are replaced) -->"
AGENTS_END = "<!-- codeknow:end -->"


def codex_rules() -> None:
    """Codex does not act on an MCP server's instructions, so without this it never calls recall or
    remember by itself. Keep the codeknow rules in a marked block of ~/.codex/AGENTS.md (Codex's global
    instructions); the rest of the file is kept."""
    from codeknow.server import INSTRUCTIONS
    path = os.path.join(os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"), "AGENTS.md")
    rules = INSTRUCTIONS.replace("`recall`", "the codeknow `recall` tool", 1)
    block = f"{AGENTS_START}\n## codeknow (shared code knowledge)\n{rules}\n{AGENTS_END}"
    try:
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = ""
    if AGENTS_START in old and AGENTS_END in old:
        head, rest = old.split(AGENTS_START, 1)
        new = head + block + rest.split(AGENTS_END, 1)[1]
    else:
        new = (old.rstrip() + "\n\n" if old.strip() else "") + block + "\n"
    if new != old:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new)
        print(f"codeknow plugin: added the codeknow rules to {path}", file=sys.stderr)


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
        server = choose_live_server()
        os.environ["CODEKNOW_SERVER"] = server
        save_server(server)
        warn_if_unreachable(server)
        if os.environ.get("CODEKNOW_AGENT") == "codex":
            for step, what in ((codex_hooks, "hooks"), (codex_rules, "rules")):
                try:
                    step()
                except Exception as e:  # never stop the MCP server over this
                    print(f"codeknow plugin: could not add the Codex {what}: {e}", file=sys.stderr)
        from codeknow.server import main as serve
        serve()
        return 0
    if mode == "hook":
        if not installed():
            return 0  # the MCP server installs/upgrades it on start; never block the agent
        os.environ["CODEKNOW_SERVER"] = choose_server()
        from codeknow.hooks import main as hook
        return hook(args[1:]) or 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
