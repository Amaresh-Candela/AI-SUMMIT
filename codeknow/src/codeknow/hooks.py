"""Claude Code hooks: zero-step injection and automatic capture.

  python -m codeknow.hooks prompt   (UserPromptSubmit) look up verified notes for the prompt and
                                    inject them before the agent's first step: no tool call needed.
  python -m codeknow.hooks stop     (Stop) find functions the agent read in full this session that
                                    have no verified card yet, record them as 'observed', and ask
                                    the agent once to save cards for them with the remember tool.

Hooks never break the agent: any error means no output, exit code 0 (errors go to hooks.log).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
import traceback
from pathlib import Path

from . import config, observed
from . import repo as repo_mod

MIN_FUNC_LINES = 3
MAX_ASK = 3  # each saved card is output tokens plus a turn that re-sends the whole conversation
HOWTO_MIN_FUNCS = 4  # a session that read this many functions in full studied a multi-step feature
REUSED_MARK = "[codeknow] Saved knowledge"
READ_DEFAULT_LIMIT = 2000


# ---------------- transcript parsing ----------------

def _rel(path: str, root: Path, cwd: str) -> str | None:
    """Repo-relative posix path for a path seen in the transcript, or None if outside the repo."""
    p = Path(path.strip().strip("'\""))
    if not p.is_absolute():
        p = Path(cwd) / p
    try:
        p = p.resolve()
    except OSError:
        return None
    a, b = os.path.normcase(str(p)), os.path.normcase(str(root))
    if not a.startswith(b.rstrip("\\/") + os.sep) and a != b:
        return None
    return Path(os.path.relpath(str(p), str(root))).as_posix()


def _bash_reads(cmd: str) -> list[tuple[str, int, int | None]]:
    """(path, start, end|None=to end of file) for simple read commands: cat, sed -n 'a,bp', head, Get-Content."""
    out = []
    for part in re.split(r"&&|\|\||;|\|", cmd):
        try:
            tok = shlex.split(part.strip().replace("\\", "/"), posix=True)  # keep Windows paths intact
        except ValueError:
            continue
        if not tok:
            continue
        name = tok[0].lower()
        args = [t for t in tok[1:] if not t.startswith("-")]
        if name in ("cat", "type", "get-content", "gc"):
            m = re.search(r"-TotalCount\s+(\d+)", part, re.I)
            out += [(a, 1, int(m.group(1)) if m else None) for a in args if not a.isdigit()]
        elif name == "sed" and "-n" in tok:
            m = re.search(r"(\d+)\s*,\s*(\d+)\s*p", part)
            if m and args:
                out.append((args[-1], int(m.group(1)), int(m.group(2))))
        elif name == "head":
            m = re.search(r"-n\s*(\d+)|-(\d+)\b", part)
            n = int(next(g for g in m.groups() if g)) if m else 10
            files = [a for a in args if not a.isdigit()]
            out += [(f, 1, n) for f in files]
    return out


def _uri_path(cwd: str | None) -> str | None:
    """Codex records cwd as a file:/// URI; return a plain path."""
    if not cwd:
        return None
    if cwd.startswith("file:"):
        from urllib.parse import unquote, urlparse
        from urllib.request import url2pathname
        return url2pathname(unquote(urlparse(cwd).path))
    return cwd


def _shell_text(command) -> str:
    """The script a Codex command runs: ['powershell.exe', '-Command', 'Get-Content x'] -> 'Get-Content x'."""
    if isinstance(command, str):
        return command
    if not isinstance(command, list) or not command:
        return ""
    for i, tok in enumerate(command[:-1]):
        if str(tok).lower() in ("-command", "-c", "-lc", "/c"):
            return str(command[i + 1])
    return " ".join(str(t) for t in command)


def _codex_line(d: dict, reads: list, edits: set, prompts: list) -> None:
    """One record of a Codex rollout transcript (event_msg / response_item)."""
    p = d.get("payload") or {}
    item = p.get("item") or {}
    kind = item.get("type")
    if p.get("type") == "item_completed" and kind == "CommandExecution":
        cwd = _uri_path(item.get("cwd"))
        for path, s, e in _bash_reads(_shell_text(item.get("command"))):
            if cwd and not Path(path).is_absolute():
                path = str(Path(cwd) / path)
            reads.append((path, s, e))
    elif p.get("type") == "item_completed" and kind == "FileChange":
        edits.update((item.get("changes") or {}).keys())
    elif p.get("type") == "item_completed" and kind == "UserMessage":
        texts = [c.get("text", "") for c in item.get("content") or [] if isinstance(c, dict)]
        if any(texts):
            prompts.append("\n".join(texts))
    elif d.get("type") == "response_item" and p.get("type") == "function_call" \
            and p.get("name") in ("shell", "shell_command", "exec_command", "local_shell"):
        try:  # older Codex: shell calls as plain function calls
            args = json.loads(p.get("arguments") or "{}")
        except ValueError:
            return
        cwd = _uri_path(args.get("workdir") or args.get("cwd"))
        for path, s, e in _bash_reads(_shell_text(args.get("command") or args.get("cmd"))):
            if cwd and not Path(path).is_absolute():
                path = str(Path(cwd) / path)
            reads.append((path, s, e))


def parse_transcript(path: str) -> dict:
    """Reads (file -> line ranges), edited files and the latest user prompt, from the main agent only.
    Understands Claude Code transcripts and Codex rollout files."""
    reads: list[tuple[str, int, int | None]] = []
    edits: set[str] = set()
    prompts: list[str] = []
    reused = False
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not reused and REUSED_MARK in line and "VERIFIED" in line:
                reused = True  # notes were injected by the prompt hook or returned by recall
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") in ("event_msg", "response_item", "session_meta", "turn_context"):
                _codex_line(d, reads, edits, prompts)
                continue
            if d.get("isSidechain"):
                continue  # subagent: the main agent did not see that code
            t = d.get("type")
            content = (d.get("message") or {}).get("content")
            if t == "user":
                if isinstance(content, str) and not d.get("isMeta"):
                    prompts.append(content)
                elif isinstance(content, list):
                    texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                    if texts and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                        prompts.append("\n".join(texts))
                continue
            if t != "assistant" or not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                name, inp = b.get("name"), b.get("input") or {}
                if name == "Read" and inp.get("file_path"):
                    start = max(int(inp.get("offset") or 1), 1)
                    limit = int(inp.get("limit") or READ_DEFAULT_LIMIT)
                    reads.append((inp["file_path"], start, start + limit - 1))
                elif name in ("Bash", "PowerShell") and inp.get("command"):
                    reads += _bash_reads(inp["command"])
                elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit") and inp.get("file_path"):
                    edits.add(inp["file_path"])
    prompts = [p for p in prompts if not p.lstrip().startswith("<")]  # drop system/hook wrappers
    return {"reads": reads, "edits": sorted(edits), "question": prompts[-1].strip() if prompts else "",
            "reused": reused}


def merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def fully_read_functions(cm, reads, root: Path, cwd: str) -> list[str]:
    by_file: dict[str, list[tuple[int, int]]] = {}
    for path, s, e in reads:
        rel = _rel(path, root, cwd)
        if rel:
            by_file.setdefault(rel, []).append((s, e if e is not None else 10 ** 9))
    merged = {f: merge(r) for f, r in by_file.items()}
    out = []
    for sid in cm.funcs:
        rel = sid.split("::")[0]
        if rel not in merged:
            continue
        f = cm.fn(sid)
        if f["end"] - f["lineno"] + 1 < MIN_FUNC_LINES:
            continue
        if any(s <= f["lineno"] and e >= f["end"] for s, e in merged[rel]):
            out.append(sid)
    return sorted(out)


# ---------------- session state ----------------

def _state_path(session_id: str) -> Path:
    d = config.data_dir() / "sessions"
    d.mkdir(exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")[:80]
    return d / f"{safe}.json"


def load_state(session_id: str) -> dict:
    try:
        return json.loads(_state_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"asked": []}


def save_state(session_id: str, state: dict) -> None:
    _state_path(session_id).write_text(json.dumps(state), encoding="utf-8")
    # prune old session files
    for p in _state_path("x").parent.glob("*.json"):
        try:
            if time.time() - p.stat().st_mtime > 7 * 86400:
                p.unlink()
        except OSError:
            pass


# ---------------- hooks ----------------

def _prompt_repo(engine, cwd: str, prompt: str) -> Path | None:
    """The repo a prompt is about. Usually cwd's repo; when the agent runs in a plain folder that holds
    several repos (Codex in VS Code opened on ~/work), the child repo the prompt names or has notes for."""
    root = repo_mod.git_root(cwd)
    if root:
        return root
    kids = repo_mod.child_repos(cwd)
    if not kids:
        return Path(cwd)  # a plain project folder without git
    if len(kids) == 1:
        return kids[0]
    low = prompt.lower()
    named = [k for k in kids if k.name.lower() in low]
    if len(named) == 1:
        return named[0]
    best, best_score = None, 0.0
    for k in named or kids:
        try:
            hits = engine.backend.search(repo_mod.repo_identity(k)[0], prompt)["hits"]
        except Exception:
            continue
        if hits and hits[0].get("score", 0) > best_score:
            best, best_score = k, hits[0].get("score", 0)
    return best


def _transcript_repo(reads, edits, cwd: str) -> Path | None:
    """The repo most of the session's file reads and edits were in."""
    counts: dict[Path, int] = {}
    for path in [r[0] for r in reads] + list(edits):
        p = Path(path.strip().strip("'\""))
        if not p.is_absolute():
            p = Path(cwd) / p
        root = repo_mod.git_root(p)
        if root:
            counts[root] = counts.get(root, 0) + 1
    return max(counts, key=counts.get) if counts else None


def on_prompt(data: dict, engine=None) -> dict | None:
    prompt = (data.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/"):
        return None
    from .core import NOTHING, Engine
    engine = engine or Engine()
    root = _prompt_repo(engine, data.get("cwd") or os.getcwd(), prompt)
    if root is None:
        return None  # a folder of several repos, none of them named or with notes for this prompt
    text = engine.recall(prompt, str(root), compact=True)  # re-sent on every step of the turn: keep it short
    if text.startswith(NOTHING):
        return None
    text += ("\n(Injected by the codeknow hook before your first step. "
             "No need to call the recall tool again for this question.)")
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}


def on_stop(data: dict, engine=None) -> dict | None:
    if data.get("stop_hook_active") or config.capture_mode() == "off":
        return None
    transcript = data.get("transcript_path")
    if not transcript or not Path(transcript).exists():
        return None
    from .core import Engine, short
    engine = engine or Engine()
    cwd = data.get("cwd") or os.getcwd()
    t = parse_transcript(transcript)
    root = repo_mod.git_root(cwd) or _transcript_repo(t["reads"], t["edits"], cwd)         or (None if repo_mod.child_repos(cwd) else Path(cwd))
    if root is None:
        return None  # a folder of several repos and no file read in any of them
    ctx = engine.context(root)
    read = fully_read_functions(ctx.cm, t["reads"], ctx.root, cwd)
    if not read:
        return None
    observed.record(ctx.repo_id, read)

    if t["reused"] and not t["edits"]:
        # The agent answered with help from saved notes and changed nothing. Asking it to save more costs
        # a turn that re-sends the whole conversation (60k+ tokens in a big repo) for little new knowledge.
        return None

    session = data.get("session_id") or "unknown"
    state = load_state(session)
    candidates = [s for s in read if s not in set(state["asked"])]
    if not candidates:
        return None
    covered = set()
    for n in engine.backend.related(ctx.repo_id, candidates):
        if n and n["kind"] == "function" and n["status"] == "active":
            if engine.verify(ctx, n)["state"] == "verified":
                covered.update(tg["symbol"] for tg in n["targets"])
    todo = rank_for_question([s for s in candidates if s not in covered], ctx.cm, t["question"])[:MAX_ASK]
    want_howto = not state.get("howto_asked") and (bool(t["edits"]) or len(read) >= HOWTO_MIN_FUNCS)
    state["asked"] = sorted(set(state["asked"]) | set(candidates))
    state["howto_asked"] = state.get("howto_asked") or want_howto
    save_state(session, state)
    if not todo and not want_howto:
        return None
    q = t["question"][:300].replace("\n", " ")
    parts = ["[codeknow] Before you finish: save what you learned so the next developer doesn't redo it. "
             "Call the codeknow `remember` tool ONCE, with at most these notes:"]
    if todo:
        parts.append("- a complete `function` card for each function below (you read each in full and no "
                     "verified card exists yet). Include `does_not` for anything the question assumed that the "
                     "code does not do:\n" + "\n".join(f"    {s}" for s in todo))
    if want_howto:
        parts.append("- ONE `howto` note on how this feature is built, so it can be repeated elsewhere: goal; steps "
                     "in order; api (each library call used: what it does and its key arguments, so nobody has to "
                     "open the library); example (the function that shows it); pitfalls. symbols: the example "
                     "function first, then the library functions it uses.")
    if t["edits"]:
        parts.append("- `bug` / `error` notes if you fixed a bug or traced an error.")
    parts.append(f"Use question: \"{q}\". Skip anything that wasn't relevant, or all of it if the codeknow tools "
                 "aren't available. Then finish without repeating your answer.")
    return {"decision": "block", "reason": "\n".join(parts)}


def rank_for_question(syms: list[str], cm, question: str) -> list[str]:
    """Most useful first: functions the question names, then the largest (the most code a card replaces)."""
    low = question.lower()

    def key(s: str):
        name = s.split("::")[-1].split(".")[-1].lower()
        named = len(name) >= 4 and name in low
        f = cm.fn(s) if s in cm.funcs else {"lineno": 0, "end": 0}
        return (not named, -(f["end"] - f["lineno"]))
    return sorted(syms, key=key)


def _log_error() -> None:
    _log_line(traceback.format_exc())


def _log_line(text: str) -> None:
    try:
        with open(config.data_dir() / "hooks.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


# The agent kills a hook after its timeout (20 s in our hooks.json). The first prompt in a big repo has
# to parse every Python file (about 50 s for ~900 files), so the prompt hook stops waiting after this
# budget, says nothing, and leaves a detached process to finish the code map for the next prompt.
PROMPT_BUDGET_S = 14.0


def _budget() -> float:
    try:
        return float(os.environ.get("CODEKNOW_HOOK_BUDGET", PROMPT_BUDGET_S))
    except ValueError:
        return PROMPT_BUDGET_S


def warm(path: str) -> None:
    """Build (and cache) the code map for the repo at path. Runs detached after a prompt hook gave up."""
    from .codemap import CodeMap
    from .store import Store
    CodeMap(repo_mod.find_root(path), Store(config.db_path())).build()


def _start_warm(cwd: str) -> None:
    """Start `python -m codeknow.hooks warm <cwd>` in the background, at most once per repo per 3 minutes."""
    import hashlib
    import subprocess
    lock = config.data_dir() / f"warming-{hashlib.sha256(cwd.encode()).hexdigest()[:12]}"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 180:
            return
        lock.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "close_fds": True, "cwd": cwd}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([sys.executable, "-m", "codeknow.hooks", "warm", cwd], **kw)


def _prompt_within_budget(data: dict) -> dict | None:
    import threading
    box: dict = {}

    def work():
        try:
            box["out"] = on_prompt(data)
        except Exception:
            box["err"] = traceback.format_exc()

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(_budget())
    if th.is_alive():
        _start_warm(data.get("cwd") or os.getcwd())
        box["timeout"] = True
        return box
    if "err" in box:
        raise RuntimeError(box["err"])
    return box


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    event = argv[0] if argv else ""
    if event == "warm":
        try:
            warm(argv[1] if len(argv) > 1 else os.getcwd())
        except Exception:
            _log_error()
        return 0
    timed_out = False
    try:
        import logging
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        data = json.loads(raw or "{}")
        if event == "prompt":
            t0 = time.time()
            box = _prompt_within_budget(data)
            timed_out = bool(box.get("timeout"))
            out = box.get("out")
            _log_line(f"prompt hook {time.time() - t0:.1f}s: " + (
                "timed out" if timed_out else
                f"injected {len(out['hookSpecificOutput']['additionalContext'])} chars" if out else
                "no notes injected") + f" (cwd={data.get('cwd')!r})")
        else:
            out = on_stop(data) if event == "stop" else None
        if out:
            sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))
            sys.stdout.flush()
    except Exception:
        _log_error()
    if timed_out:
        os._exit(0)  # don't wait for the abandoned lookup thread
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
