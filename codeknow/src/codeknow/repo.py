"""Repository identity and file listing."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
             ".tox", ".mypy_cache", ".pytest_cache", "build", "dist", ".idea", ".vscode"}
MAX_FILE_BYTES = 2_000_000


def git(root: Path | str, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           timeout=10, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def find_root(path: Path | str) -> Path:
    p = Path(path).resolve()
    if p.is_file():
        p = p.parent
    top = git(p, "rev-parse", "--show-toplevel")
    return Path(top).resolve() if top else p


def git_root(path: Path | str) -> Path | None:
    """The git work tree containing path, or None when path is not inside one."""
    p = Path(path)
    if not p.is_absolute() or not p.exists():
        return None
    if p.is_file():
        p = p.parent
    top = git(p, "rev-parse", "--show-toplevel")
    return Path(top).resolve() if top else None


def child_repos(path: Path | str, depth: int = 2, limit: int = 20) -> list[Path]:
    """Git work trees just below a folder that is not itself a repo (e.g. an editor opened on ~/work)."""
    found: list[Path] = []
    level = [Path(path)]
    for _ in range(depth):
        nxt: list[Path] = []
        for d in level:
            try:
                kids = sorted(k for k in d.iterdir() if k.is_dir())
            except OSError:
                continue
            for k in kids:
                if k.name in SKIP_DIRS or k.name.startswith("."):
                    continue
                if (k / ".git").exists():
                    found.append(k.resolve())
                    if len(found) >= limit:
                        return found
                else:
                    nxt.append(k)
        level = nxt
    return found


def normalize_remote(url: str) -> str:
    """git@github.com:Acme/Repo.git and https://user@github.com/acme/repo -> github.com/acme/repo"""
    u = url.strip().lower()
    u = re.sub(r"^[a-z+]+://", "", u)          # scheme
    u = re.sub(r"^[^@/]+@", "", u)             # user@
    u = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", u)  # scp-style host:path
    u = re.sub(r":\d+/", "/", u)               # port
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return u


def repo_identity(root: Path) -> tuple[str, str]:
    remote = git(root, "config", "--get", "remote.origin.url")
    if remote:
        norm = normalize_remote(remote)
    else:
        norm = "local:" + str(root).replace("\\", "/").lower()
    return hashlib.sha256(norm.encode()).hexdigest()[:16], norm


def head(root: Path) -> tuple[str | None, str | None]:
    return git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "--abbrev-ref", "HEAD")


def author(root: Path) -> str | None:
    from . import config
    return config.get("author") or git(root, "config", "user.name")


def list_files(root: Path) -> list[str]:
    """Repo-relative posix paths, honoring .gitignore when this is a git repo."""
    out = git(root, "ls-files", "-co", "--exclude-standard")
    files: list[str] = []
    if out is not None:
        for line in out.splitlines():
            if not line or any(part in SKIP_DIRS for part in line.split("/")[:-1]):
                continue
            files.append(line)
        return sorted(set(files))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            rel = Path(dirpath, f).relative_to(root).as_posix()
            files.append(rel)
    return sorted(files)


def file_sha(root: Path, rel: str) -> str | None:
    try:
        return hashlib.sha256((root / rel).read_bytes()).hexdigest()[:16]
    except OSError:
        return None
