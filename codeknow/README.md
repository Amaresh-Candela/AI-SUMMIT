# codeknow: shared, verified code knowledge for coding agents (MCP server)

An agent explores code once and saves what it learned as **notes** tied to the functions they describe. The next agent, on any developer's machine, gets those notes **only if the code is still the same**. If it is, the agent answers without re-reading the code.

## Install

```powershell
cd "D:\AI SUMMIT\codeknow"
pip install -e ".[test]"
```

## How the pieces fit

```
Agent ──MCP stdio──► codeknow MCP server (each dev machine: code map, keys, verification)
                          │  HTTP, no auth: the secret link is the only key
                          ▼
                     codeknow team server (one per team: notes, embeddings via Ollama, search)
```

Without `CODEKNOW_SERVER`, the MCP server uses a local database instead (solo mode).

## 1. Start the team server (once, on one machine)

```powershell
$env:CODEKNOW_OLLAMA_URL = "http://10.28.3.173:11434"
codeknow-server --host 0.0.0.0 --port 8765
```

It prints the link, for example `http://10.28.3.50:8765/k/yk7afKcH...`. That link is the only key: anyone who has it can read and write every note. Share it only inside your team or network. The secret is saved in `~/.codeknow/server_secret`, so the link stays the same after a restart. Delete that file to issue a new link.

## 2. Set up each developer's machine

```powershell
codeknow config set server http://<server-ip>:8765/k/<secret>
claude mcp add codeknow --scope user -- python -m codeknow.server
codeknow install-hooks --scope user
```

- `config set` saves the link in `~/.codeknow/config.json`. The MCP server and the hooks both read it from there. Environment variables still override it.
- `install-hooks` adds two hooks to Claude Code's `settings.json` and keeps any hooks you already have. Run it again at any time; it won't add duplicates. Use `--remove` to take them out, or `--scope project` for one repo only.
- Developers don't need Ollama; the team server computes embeddings.
- Other MCP clients (Cursor, Codex, VS Code): register a stdio server with command `python -m codeknow.server`. Hooks are Claude Code only for now.

### What the hooks do

| Hook | When | What it does | Agent cost |
|---|---|---|---|
| `UserPromptSubmit` | you send a prompt | runs `recall` and injects VERIFIED/PARTIAL notes before the agent's first step | **0 extra steps**. Nothing is injected on a miss |
| `Stop` | the agent finishes | finds functions the agent read **in full** this session (Read tool, `cat`, `sed -n`, `head`, `Get-Content`; partial reads are combined; subagent reads don't count) that have no verified card yet, then asks the agent **once** to save cards for them | one extra step, only when there is something new to save |

Cards saved after the Stop hook saw the read get grounding **observed** (proven read) instead of **claimed**. Turn capture off with `codeknow config set capture off`. Hook errors never reach the agent; they're logged to `~/.codeknow/hooks.log`.

**Repos are matched by their git remote URL**, so every developer's checkout of the same repo shares notes. A repo without a remote is only matched on the machine where it lives.

### Settings

Set them with `codeknow config set <key> <value>`, or with the environment variable, which takes priority.

| Variable (config key) | Default | Meaning |
|---|---|---|
| `CODEKNOW_SERVER` (`server`) | unset | team server link. Unset = local database only |
| `CODEKNOW_CAPTURE` (`capture`) | `ask` | Stop hook: `ask` = ask the agent to save cards for code it read; `off` = never |
| `CODEKNOW_OLLAMA_URL` (`ollama_url`) | `http://localhost:11434` | Ollama server for embeddings (team server, or the client in solo mode) |
| `CODEKNOW_EMBED_MODEL` | `nomic-embed-text-v2-moe:latest` | embedding model |
| `CODEKNOW_HOME` | `~/.codeknow` | folder for the local database, code-map cache and server secret |
| `CODEKNOW_DB` | `<CODEKNOW_HOME>/knowledge.db` | SQLite database (don't put it on a network drive) |
| `CODEKNOW_MIN_SIMILARITY` | `0.33` | similarity a note needs to be served (calibrated for the nomic model) |
| `CODEKNOW_BUDGET_CHARS` | `6000` | maximum size of one injected note |
| `CODEKNOW_REPO` | the client's root, otherwise the working folder | repo to work on |
| `CODEKNOW_HOOK_BUDGET` | `14` | seconds the prompt hook waits for a lookup. On a first, cold index of a big repo it gives up quietly and finishes the code map in a background process, so the next prompt is fast (the agent kills hooks after 20 s) |

## What the agent sees

- **Tools:** `recall(question, files?, symbols?, error_text?)`, `remember(notes, question?)`, `flag(note_id, reason)`
- **Resources:** `knowledge://stats`, `knowledge://note/{id}`
- **Prompts:** `ask-with-memory`, `save-this`
- **Server instructions:** call `recall` first; trust VERIFIED notes; read code only for CHANGED and "not covered" parts; always read code before editing; `remember` after answering; `flag` wrong notes.

## Note kinds

| kind | required fields | symbols |
|---|---|---|
| `function` | purpose, inputs, returns, steps, branches, side_effects, errors_raised, state, not_covered (optional: does_not, edge_cases, thread_safety, examples) | exactly one function |
| `fact` | statement | functions/files it's about (served only alongside a function card) |
| `error` | message, cause, fix_hint | where it's raised (first) and handled |
| `bug` | title, symptom, root_cause, state (open/fixed/wont_fix) | where the bug lives |

For a function card, the server fills in the signature, location, calls, called-by and depends-on fields from the code. It then **checks the card against the code**: every exception raised, every function called and every constant used must be mentioned. A card that misses any of these is saved as `incomplete` and never served as verified.

`does_not` lists what a reader might wrongly assume ("does not retry"). It is shown right after the branches, so an agent whose question assumes the opposite can answer from the note instead of re-reading the code to check.

**One card per function.** Saving a card for a function that already has a card still matching the code saves nothing: it counts as a reuse of the existing card ("Kept n_..."). To replace a wrong card, `flag` it first.

**Injected cards are compact.** The prompt hook's text is re-sent on every step of the agent's turn, so it leaves out the signature, callers, dependencies and state fields. `recall` with `symbols` returns full cards.

## The match key ("is the code unchanged?")

Each function's key covers:
- its own parsed code (formatting, comments and docstrings are ignored)
- every repo function it calls, all the way down (including methods inherited through `importlib.import_module("pkg-with-dash.mod")` aliases)
- the constants and class attributes it reads
- the config files it references
- the classes it uses
- the versions of the libraries it imports
- the whole module, when it uses dynamic code (`eval`, `getattr`, star imports) — fail-safe

If any part changes, the note is shown as PARTIAL and the change is named, for example `constant MAX_RETRIES changed: 3 -> 5`.

## CLI (debugging)

```powershell
codeknow recall "how does greet work" --repo path\to\repo
codeknow key greet --repo path\to\repo
codeknow stats
codeknow config show
```

## Tests

```powershell
python -m pytest -q -p no:anyio
```

Set `CODEKNOW_OLLAMA_URL` to also run the live embedding test.

## Not built yet (next phases)

- Postgres + pgvector storage for the team server. It uses SQLite in one process today, which is fine for a team's worth of notes.
- An offline cache: if the team server is down, `recall` returns "No saved knowledge." and `remember` reports NOT SAVED.
- Hooks for Codex and other agents (Claude Code only today).
- Languages other than Python get file-level keys only. Function-level analysis for other languages needs tree-sitter.
- Benchmark suite.
