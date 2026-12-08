"""Wait for the Cloudflare quick-tunnel link, point the plugin at it, and republish the marketplace.

  python publish_link.py <cloudflared-log> <codeknow-home>

Quick-tunnel links change on every restart, so start.bat runs this each time. It rewrites TEAM_SERVER and
WHEEL in launch.py and the link in README.md, bumps the plugin version (so Claude Code fetches the new
launcher instead of a cached one), commits, and pushes to the share repo the tunnel serves.
"""
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "codeknow"
WHEEL_NAME = "codeknow-0.1.2-py3-none-any.whl"
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def wait_for_link(log: Path, seconds: int = 90) -> str:
    end = time.time() + seconds
    while time.time() < end:
        if log.exists():
            m = URL_RE.search(log.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(0)
        time.sleep(1)
    sys.exit(f"No tunnel link in {log} after {seconds}s. Check the 'codeknow tunnel' window.")


def git(*args: str) -> None:
    ident = ["-c", "user.name=robot-lab", "-c", "user.email=robot-lab@localhost"]
    subprocess.run(["git", "-C", str(REPO), *ident, *args], check=True, stdout=subprocess.DEVNULL)


def main() -> None:
    # first argument: the quick-tunnel log to read the link from, or a fixed https:// link (named tunnel)
    target, home = sys.argv[1], Path(sys.argv[2])
    secret = (home / "server_secret").read_text().strip()
    fixed = target.startswith("https://")
    base = target.rstrip("/") if fixed else wait_for_link(Path(target))

    launch = PLUGIN / "launch.py"
    old = launch.read_text(encoding="utf-8")
    s = re.sub(r'^TEAM_SERVER = ".*"$', f'TEAM_SERVER = "{base}/k/{secret}"', old, flags=re.M)
    s = re.sub(r'^WHEEL = ".*"$', f'WHEEL = "{base}/{WHEEL_NAME}"', s, flags=re.M)

    if s != old:  # link changed: republish (a fixed link only does this once)
        launch.write_text(s, encoding="utf-8")
        readme = REPO / "README.md"
        text = readme.read_text(encoding="utf-8")
        text = re.sub(r"https://[A-Za-z0-9.-]+(?=/(?:codeknow-plugin\.git|codeknow-[\d.]+-py3|k/))", base, text)
        readme.write_text(text, encoding="utf-8")

        version = "0.1." + datetime.now().strftime("%Y%m%d%H%M")
        for pj in (PLUGIN / ".claude-plugin" / "plugin.json", PLUGIN / ".codex-plugin" / "plugin.json"):
            if pj.exists():
                meta = json.loads(pj.read_text(encoding="utf-8"))
                meta["version"] = version
                pj.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        git("add", "-A")
        git("commit", "-m", f"Point plugin at {base}")
        git("push", "--quiet", "share", "HEAD:master")
        print("\n Plugin republished with this link.")
    else:
        print("\n Link unchanged - teammates need to do nothing.")

    note = (" This link is fixed: teammates set it up once."
            if fixed else " This link changes every time start.bat runs.")
    print(f"""
==================================================================
 codeknow is running.  Link: {base}
==================================================================
 Claude Code (remove the old one first if they had it):

   /plugin marketplace remove codeknow-team
   /plugin marketplace add {base}/codeknow-plugin.git
   /plugin install codeknow@codeknow-team

 Codex (in a terminal):

   codex plugin marketplace remove codeknow-team
   codex plugin marketplace add {base}/codeknow-plugin.git
   codex plugin add codeknow@codeknow-team
   then in Codex: /hooks  -> trust the two codeknow hooks

 opencode (in a terminal):

   python -m pip install --upgrade {base}/{WHEEL_NAME}
   python -m codeknow.cli setup-opencode --server {base}/k/{secret}

 Then restart the agent.

 Team server: {base}/k/{secret}
{note}
 Keep this window and the three minimized ones open.
==================================================================
""")


if __name__ == "__main__":
    main()
