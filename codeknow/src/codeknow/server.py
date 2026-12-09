"""codeknow MCP server (stdio). Run with `codeknow-mcp` or `python -m codeknow.server`."""

from __future__ import annotations

import logging
import os
import warnings
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import anyio
from mcp.server.mcpserver import Context, MCPServer

from .core import Engine

INSTRUCTIONS = """codeknow holds verified knowledge about this repository's code, saved by earlier agent sessions (yours and other developers').
- Before exploring code to answer a question or start a task, call `recall` once with the user's question (and any pasted error text as error_text). Skip this if a [codeknow] note was already injected into the conversation for this question.
- A VERIFIED note means the code it describes is unchanged since it was learned: answer behavior questions from it and do not re-read that code.
- Read code only for parts marked CHANGED, parts listed as 'Not covered', or questions the notes do not answer (e.g. optimize, rewrite).
- Always read the real code before editing it.
- A `howto` note says how a feature is built (steps, the library calls with what each does, an example, pitfalls): follow it instead of re-reading its example or the library.
- After you answer a question about code, or diagnose/fix an error or bug, call `remember` ONCE with at most 3 `function` cards and 1 `howto` note:
  a `function` card for each of the (at most 3) functions most central to the question that you fully read (purpose, inputs, returns, plain-language steps,
  branches, side effects, errors raised, state, not covered, and `does_not`: things a reader might wrongly assume, e.g. "does not retry");
  one `howto` note when you implemented or studied a feature that spans several functions (goal, steps, api, example, pitfalls);
  plus `error` / `bug` notes for errors you traced or bugs you found or fixed. Name every function a card's function calls and every constant it uses.
  Save only what the code does. If you answered with help from codeknow notes and changed no code, save nothing.
  Never save a card for a function that already has a VERIFIED card, even if you re-read its code (flag it first if it is wrong).
- If a note contradicts the code you are reading, call `flag` with the note id and what is wrong."""

mcp = MCPServer(name="codeknow", instructions=INSTRUCTIONS)
_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine


async def _repo_path(ctx: Context | None, repo_path: str | None) -> str:
    if repo_path:
        return repo_path
    if os.environ.get("CODEKNOW_REPO"):
        return os.environ["CODEKNOW_REPO"]
    if ctx is not None:
        try:
            # roots is deprecated in newer MCP specs but still what most clients send; fall back to cwd
            with anyio.fail_after(3), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                res = await ctx.session.list_roots()
            for root in res.roots:
                u = urlparse(str(root.uri))
                if u.scheme == "file":
                    p = unquote(u.path)
                    if os.name == "nt" and p.startswith("/") and len(p) > 2 and p[2] == ":":
                        p = p[1:]
                    if Path(p).exists():
                        return p
        except Exception:
            pass  # client does not support roots
    return os.getcwd()


@mcp.tool(description=(
    "Look up saved, verified knowledge about this repo's code before exploring it. "
    "Pass the user's question; optionally files, symbols (function names) or error_text. "
    "Returns notes checked against the current code, or 'No saved knowledge.'"))
async def recall(question: str, files: list[str] | None = None, symbols: list[str] | None = None,
                 error_text: str | None = None, repo_path: str | None = None, ctx: Context | None = None) -> str:
    root = await _repo_path(ctx, repo_path)
    return await anyio.to_thread.run_sync(lambda: engine().recall(question, root, files, symbols, error_text))


@mcp.tool(description=(
    "Save what you learned so other agents need not re-read the code. notes: list of objects "
    "{kind, symbols, ...fields}. kind=function (symbols: exactly one function; fields: purpose, inputs, returns, "
    "steps, branches, side_effects, errors_raised, state, not_covered; optional does_not (what it does NOT do that a "
    "reader might assume), edge_cases, thread_safety, examples), "
    "kind=fact (statement), kind=error (message, cause, fix_hint; optional handled_by), "
    "kind=bug (title, symptom, root_cause, state=open|fixed|wont_fix; optional fix, commit, workaround), "
    "kind=howto (goal, steps, api, example, pitfalls; symbols: the example function first, then the library "
    "functions it uses). At most 3 function cards and 1 howto per call. "
    "Write 'none' for fields that do not apply. question: the user's original question."))
async def remember(notes: list[dict[str, Any]], question: str | None = None, agent: str | None = None,
                   repo_path: str | None = None, ctx: Context | None = None) -> str:
    root = await _repo_path(ctx, repo_path)
    return await anyio.to_thread.run_sync(lambda: engine().remember(notes, root, question, agent))


@mcp.tool(description="Mark a saved note as wrong (it stops being served). Give the note id and what is wrong.")
async def flag(note_id: str, reason: str) -> str:
    return await anyio.to_thread.run_sync(lambda: engine().flag(note_id, reason))


@mcp.resource("knowledge://stats", name="stats", description="Saved notes and lookup statistics for this repo")
async def stats() -> str:
    root = await _repo_path(None, None)
    return await anyio.to_thread.run_sync(lambda: engine().stats_text(root))


@mcp.resource("knowledge://note/{note_id}", name="note", description="One saved note, checked against current code")
async def note(note_id: str) -> str:
    root = await _repo_path(None, None)
    return await anyio.to_thread.run_sync(lambda: engine().show(note_id, root))


@mcp.prompt(name="ask-with-memory", description="Answer a code question using saved knowledge first")
def ask_with_memory(question: str) -> str:
    return (f"Call the codeknow `recall` tool with this question first, answer from VERIFIED notes, and read code "
            f"only for what they do not cover. Afterwards save complete notes with `remember`.\n\nQuestion: {question}")


@mcp.prompt(name="save-this", description="Save what this session learned about the code")
def save_this() -> str:
    return ("Call the codeknow `remember` tool now. Save one complete `function` card for each function you fully "
            "read in this session, an `error` note for each error message you traced, and a `bug` note for each bug "
            "you found or fixed. Include the user's original question.")


def main() -> None:
    # request logs would print the team server link (which is the only access key)
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    _warm_in_background()
    mcp.run("stdio")


def _warm_in_background() -> None:
    """Parse the repo while the agent starts up, so the first prompt hook and recall find a warm code map."""
    import threading

    def work():
        try:
            from .hooks import warm
            warm(os.environ.get("CODEKNOW_REPO") or os.getcwd())
        except Exception:
            pass  # recall builds it on demand anyway

    threading.Thread(target=work, daemon=True).start()


if __name__ == "__main__":
    main()
