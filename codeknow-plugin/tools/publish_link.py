"""Build and publish a local marketplace snapshot for the current share URL."""
import json
import re
import shutil
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from codeknow.teamserver import load_secret

REPO = Path(__file__).resolve().parent.parent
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


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    ident = ["-c", "user.name=Codeknow", "-c", "user.email=codeknow@localhost"]
    return subprocess.run(
        ["git", "-C", str(repo), *ident, *args],
        check=check, stdout=subprocess.PIPE, text=True,
    )


def publish(base: str, secret: str, wheel_name: str, state: Path, share: Path) -> None:
    bare = share / "codeknow-plugin.git"
    if not bare.exists():
        git(share, "init", "--bare", "--initial-branch=master", str(bare))

    with TemporaryDirectory(dir=state) as temp:
        snapshot = Path(temp)
        git(snapshot, "init", "--initial-branch=master")
        has_release = git(bare, "show-ref", "--verify", "--quiet", "refs/heads/master",
                          check=False).returncode == 0
        if has_release:
            git(snapshot, "fetch", "--quiet", str(bare), "master")
            git(snapshot, "reset", "--mixed", "FETCH_HEAD")

        for directory in (".claude-plugin", "plugins"):
            shutil.copytree(REPO / directory, snapshot / directory,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        plugin = snapshot / "plugins" / "codeknow"
        launch = plugin / "launch.py"
        old = launch.read_text(encoding="utf-8")
        content = re.sub(r'^TEAM_SERVER = ".*"$',
                         lambda _: f'TEAM_SERVER = "{base}/k/{secret}"', old, flags=re.M)
        content = re.sub(r'^WHEEL = ".*"$',
                         lambda _: f'WHEEL = "{base}/{wheel_name}"', content, flags=re.M)
        launch.write_text(content, encoding="utf-8")

        readme = (REPO / "README.md").read_text(encoding="utf-8")
        readme = re.sub(r"https://[A-Za-z0-9.-]+(?=/(?:codeknow-plugin\.git|codeknow-[\d.]+-py3|k/))", base, readme)
        readme = re.sub(r"codeknow-[\d.]+-py3-none-any\.whl", wheel_name, readme)
        (snapshot / "README.md").write_text(readme, encoding="utf-8")

        manifests = [plugin / ".claude-plugin" / "plugin.json", plugin / ".codex-plugin" / "plugin.json"]
        for manifest in manifests:
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if has_release:
                path = manifest.relative_to(snapshot).as_posix()
                previous = git(snapshot, "show", f"HEAD:{path}", check=False)
                if previous.returncode == 0:
                    meta["version"] = json.loads(previous.stdout)["version"]
            manifest.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        git(snapshot, "add", "-A")
        if not git(snapshot, "diff", "--cached", "--name-only").stdout:
            return

        # Version bumps invalidate cached launchers when the marketplace changes.
        release = time.time_ns() // 1_000_000
        for manifest in manifests:
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            meta["version"] = f"0.1.{release}"
            manifest.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        git(snapshot, "add", "-A")
        git(snapshot, "commit", "--quiet", "-m", "Update Codeknow marketplace")
        git(snapshot, "push", "--quiet", str(bare), "HEAD:master")
        git(bare, "update-server-info")


def main() -> None:
    target, state, share = sys.argv[1:]
    base = target.rstrip("/") if target.startswith(("http://", "https://")) else wait_for_link(Path(target))
    secret = load_secret()
    wheel_name = f"codeknow-{version('codeknow')}-py3-none-any.whl"
    if not (Path(share) / wheel_name).is_file():
        sys.exit(f"Missing wheel: {wheel_name}")
    publish(base, secret, wheel_name, Path(state), Path(share))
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

   python -m pip install --upgrade {base}/{wheel_name}
   python -m codeknow.cli setup-opencode --server {base}/k/{secret}

 Then restart the agent.

 Team server: {base}/k/{secret}

 Keep the minimized server windows open.
==================================================================
""")


if __name__ == "__main__":
    main()
