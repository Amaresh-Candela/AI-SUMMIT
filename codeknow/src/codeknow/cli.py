"""Command line.

  codeknow install-hooks [--scope user|project|local] [--remove]   # Claude Code hooks
  codeknow setup-opencode [--server URL] [--remove]                 # opencode plugin + MCP server
  codeknow config set server http://host:8765/k/<secret>           # shared by MCP server and hooks
  codeknow config show
  codeknow recall "question" [--repo PATH] [--error TEXT]
  codeknow remember notes.json [--repo PATH] [--question TEXT]
  codeknow flag NOTE_ID "reason"
  codeknow show NOTE_ID [--repo PATH]
  codeknow stats [--repo PATH]
  codeknow key SYMBOL [--repo PATH]     # print a function's match key
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config, repo as repo_mod


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="codeknow")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recall"); r.add_argument("question"); r.add_argument("--repo"); r.add_argument("--error")
    m = sub.add_parser("remember"); m.add_argument("file"); m.add_argument("--repo"); m.add_argument("--question")
    f = sub.add_parser("flag"); f.add_argument("note_id"); f.add_argument("reason")
    s = sub.add_parser("show"); s.add_argument("note_id"); s.add_argument("--repo")
    st = sub.add_parser("stats"); st.add_argument("--repo")
    k = sub.add_parser("key"); k.add_argument("symbol"); k.add_argument("--repo")
    ih = sub.add_parser("install-hooks", help="add the codeknow hooks to Claude Code settings")
    ih.add_argument("--scope", choices=["user", "project", "local"], default="user")
    ih.add_argument("--project", help="project folder for --scope project/local (default: current folder)")
    ih.add_argument("--settings", help="explicit settings.json path")
    ih.add_argument("--remove", action="store_true")
    oc = sub.add_parser("setup-opencode", help="add the codeknow plugin and MCP server to opencode")
    oc.add_argument("--server", help="team server link to save in the codeknow config")
    oc.add_argument("--remove", action="store_true")
    c = sub.add_parser("config"); cs = c.add_subparsers(dest="action", required=True)
    cset = cs.add_parser("set"); cset.add_argument("key", choices=sorted(config.KEYS)); cset.add_argument("value")
    cun = cs.add_parser("unset"); cun.add_argument("key", choices=sorted(config.KEYS))
    cs.add_parser("show")
    a = p.parse_args(argv)

    if a.cmd == "setup-opencode":
        from .opencode import setup
        if a.server and not a.remove:
            config.set_setting("server", a.server)
            print(f"Saved team server in {config.config_file()}")
        for m in setup(remove=a.remove):
            print(m)
        if not a.remove:
            print("Restart opencode to load it.")
        return 0
    if a.cmd == "install-hooks":
        from .install import install, settings_path
        path = Path(a.settings) if a.settings else settings_path(a.scope, Path(a.project) if a.project else None)
        print(install(path, remove=a.remove))
        if not a.remove:
            print("Hooks read settings from", config.config_file(),
                  "- set the team server with: codeknow config set server <link>")
        return 0
    if a.cmd == "config":
        if a.action == "set":
            config.set_setting(a.key, a.value)
        elif a.action == "unset":
            config.set_setting(a.key, None)
        for key in sorted(config.KEYS):
            v = config.get(key)
            if v and key == "server":
                v = v.split("/k/")[0] + "/k/****"  # don't print the secret
            print(f"{key:<15} {v if v is not None else '(default)'}")
        return 0
    if a.cmd == "key":
        from .codemap import CodeMap, key_parts
        cm = CodeMap(repo_mod.find_root(a.repo or "."), None).build()
        sid = cm.resolve_symbol(a.symbol)
        d = cm.detail(sid)
        print(json.dumps({"symbol": sid, "key_parts": key_parts(d), "detail": d}, indent=2))
        return 0
    from .core import Engine
    e = Engine()
    if a.cmd == "recall":
        print(e.recall(a.question, a.repo, error_text=a.error))
    elif a.cmd == "remember":
        with open(a.file, encoding="utf-8") as fh:
            print(e.remember(json.load(fh), a.repo, a.question, agent="cli"))
    elif a.cmd == "flag":
        print(e.flag(a.note_id, a.reason))
    elif a.cmd == "show":
        print(e.show(a.note_id, a.repo))
    elif a.cmd == "stats":
        print(e.stats_text(a.repo))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
