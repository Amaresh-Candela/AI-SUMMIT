"""opencode integration: a plugin file + the MCP server entry, written into opencode's global config.

  codeknow setup-opencode [--server URL] [--remove]

The plugin gives opencode what the Claude Code hooks give Claude Code:
  - before each prompt: verified notes for the prompt are added to that turn's system prompt
  - while working: file reads / shell reads / edits are logged in a small Claude-style transcript
  - when the session goes idle: the Stop logic runs on that transcript and, if functions were read
    with no verified card, the agent is asked once (a follow-up prompt) to save cards with `remember`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PLUGIN_JS = r"""// codeknow for opencode (written by `codeknow setup-opencode`; re-run it to update).
import { spawn } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"

const PYTHON = __PYTHON__
const TAG = "[codeknow]"

function hook(event, data) {
  return new Promise((resolve) => {
    let out = ""
    let done = false
    const finish = (v) => { if (!done) { done = true; clearTimeout(timer); resolve(v) } }
    const p = spawn(PYTHON, ["-m", "codeknow.hooks", event], { stdio: ["pipe", "pipe", "ignore"], windowsHide: true })
    const timer = setTimeout(() => { try { p.kill() } catch {} finish(null) }, 20000)
    p.on("error", () => finish(null))
    p.stdout.on("data", (d) => { out += d })
    p.on("close", () => { try { finish(out.trim() ? JSON.parse(out) : null) } catch { finish(null) } })
    p.stdin.end(JSON.stringify(data))
  })
}

export const CodeknowPlugin = async ({ client, directory }) => {
  const dir = path.join(os.tmpdir(), "codeknow-opencode")
  fs.mkdirSync(dir, { recursive: true })
  const transcript = (id) => path.join(dir, String(id).replace(/[^\w-]/g, "_") + ".jsonl")
  const log = (id, obj) => { try { fs.appendFileSync(transcript(id), JSON.stringify(obj) + "\n") } catch {} }
  const context = new Map()   // sessionID -> notes for the current turn
  const asked = new Set()     // sessions where we just sent the save request

  return {
    "chat.message": async (input, output) => {
      const text = (output.parts || [])
        .filter((p) => p.type === "text" && !p.synthetic)
        .map((p) => p.text).join("\n").trim()
      if (!text || text.startsWith(TAG)) return
      context.delete(input.sessionID)
      log(input.sessionID, { type: "user", message: { role: "user", content: text } })
      const r = await hook("prompt", { prompt: text, cwd: directory, session_id: input.sessionID })
      const notes = r && r.hookSpecificOutput && r.hookSpecificOutput.additionalContext
      if (notes) context.set(input.sessionID, notes)
    },

    "experimental.chat.system.transform": async (input, output) => {
      const notes = input && input.sessionID && context.get(input.sessionID)
      if (notes && Array.isArray(output.system)) output.system.push(notes)
    },

    "tool.execute.after": async (input) => {
      const a = input.args || {}
      const file = a.filePath || a.file_path || a.path
      let use = null
      if (input.tool === "read" && file) {
        const start = Math.max(Number(a.offset || 0), 0) + 1
        use = { name: "Read", input: { file_path: file, offset: start, limit: Number(a.limit || 2000) } }
      } else if (input.tool === "bash" && a.command) {
        use = { name: "Bash", input: { command: a.command } }
      } else if (["edit", "write", "patch", "multiedit"].includes(input.tool) && file) {
        use = { name: "Edit", input: { file_path: file } }
      }
      if (use) log(input.sessionID, { type: "assistant", message: { content: [{ type: "tool_use", ...use }] } })
    },

    event: async ({ event }) => {
      if (!event || event.type !== "session.idle") return
      const id = event.properties && event.properties.sessionID
      if (!id || !fs.existsSync(transcript(id))) return
      const active = asked.delete(id)
      const r = await hook("stop", { session_id: id, transcript_path: transcript(id), cwd: directory, stop_hook_active: active })
      if (!r || r.decision !== "block" || !r.reason) return
      asked.add(id)
      const send = client.session.promptAsync || client.session.prompt
      Promise.resolve(send.call(client.session, { path: { id }, body: { parts: [{ type: "text", text: r.reason }] } }))
        .catch(() => {})
    },
  }
}
"""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "opencode"


def plugin_path() -> Path:
    return config_dir() / "plugins" / "codeknow.js"


def _config_file() -> Path:
    d = config_dir()
    for name in ("opencode.json", "opencode.jsonc"):
        if (d / name).exists():
            return d / name
    return d / "opencode.json"


def setup(remove: bool = False) -> list[str]:
    msgs = []
    pp = plugin_path()
    if remove:
        if pp.exists():
            pp.unlink()
            msgs.append(f"Removed {pp}")
    else:
        pp.parent.mkdir(parents=True, exist_ok=True)
        py = json.dumps(Path(sys.executable).as_posix())
        pp.write_text(PLUGIN_JS.replace("__PYTHON__", py), encoding="utf-8")
        msgs.append(f"Wrote opencode plugin {pp}")

    cf = _config_file()
    try:
        cfg = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {}
    except ValueError:
        entry = {"type": "local", "command": [Path(sys.executable).as_posix(), "-m", "codeknow.server"]}
        msgs.append(f"{cf} has comments, so it was left alone. Add this under \"mcp\" -> \"servers\" yourself:\n"
                    f"  \"codeknow\": {json.dumps(entry)}")
        return msgs
    servers = cfg.setdefault("mcp", {}).setdefault("servers", {})
    if remove:
        servers.pop("codeknow", None)
        if not servers:
            cfg["mcp"].pop("servers")
        if not cfg["mcp"]:
            cfg.pop("mcp")
    else:
        cfg.setdefault("$schema", "https://opencode.ai/config.json")
        servers["codeknow"] = {"type": "local", "command": [Path(sys.executable).as_posix(), "-m", "codeknow.server"]}
    cf.parent.mkdir(parents=True, exist_ok=True)
    cf.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    msgs.append(f"{'Removed' if remove else 'Added'} the codeknow MCP server {'from' if remove else 'in'} {cf}")
    return msgs
