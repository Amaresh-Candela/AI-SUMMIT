import json
import subprocess
import sys

from codeknow import hooks
from codeknow.install import install

from conftest import GREET_CARD, SEND_GCODE_CARD, edit, write_repo

SEND = "robot/robo.py::RobotClass._send_gcode"
INIT = "robot/robo.py::RobotClass.__init__"


def transcript(tmp_path, repo, tool_uses, prompt="How does _send_gcode work?", extra=()):
    lines = [{"type": "user", "message": {"role": "user", "content": prompt}}]
    for name, inp in tool_uses:
        lines.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})
        lines.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "..."}]}})
    lines += list(extra)
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    return str(p)


def stop_input(path, repo, session="s1", active=False):
    return {"session_id": session, "transcript_path": path, "cwd": str(repo), "stop_hook_active": active}


# ---------- transcript parsing ----------

def test_parse_reads_edits_and_prompt(tmp_path, repo):
    path = transcript(tmp_path, repo, [
        ("Read", {"file_path": str(repo / "robot" / "robo.py")}),
        ("Read", {"file_path": str(repo / "robot" / "serial_utils.py"), "offset": 1, "limit": 2}),
        ("Bash", {"command": f"sed -n '1,4p' {(repo / 'hello.py').as_posix()}"}),
        ("Edit", {"file_path": str(repo / "hello.py"), "old_string": "a", "new_string": "b"}),
    ], extra=[
        {"type": "assistant", "isSidechain": True,
         "message": {"content": [{"type": "tool_use", "name": "Read",
                                  "input": {"file_path": str(repo / "robot" / "config_loader.py")}}]}},
        {"type": "api-request-blob", "message": {"content": [{"type": "tool_use", "name": "Read",
                                                              "input": {"file_path": "x.py"}}]}},
    ])
    t = hooks.parse_transcript(path)
    assert t["question"] == "How does _send_gcode work?"
    assert len(t["reads"]) == 3 and t["edits"] == [str(repo / "hello.py")]

    from codeknow.codemap import CodeMap
    cm = CodeMap(repo).build()
    read = hooks.fully_read_functions(cm, t["reads"], repo.resolve(), str(repo))
    assert SEND in read and INIT in read
    assert "robot/serial_utils.py::write" not in read            # 2 lines: below the minimum size
    assert "robot/serial_utils.py::read_reply" not in read       # only lines 1-2 were read
    assert "robot/config_loader.py::load" not in read            # read by a subagent only
    assert "hello.py::greet" not in read                         # 2-line function


def test_partial_reads_are_combined(tmp_path, repo):
    from codeknow.codemap import CodeMap
    cm = CodeMap(repo).build()
    f = cm.fn(SEND)
    mid = (f["lineno"] + f["end"]) // 2
    p = str(repo / "robot" / "robo.py")
    reads = [(p, 1, mid), (p, mid + 1, f["end"])]
    assert SEND in hooks.fully_read_functions(cm, reads, repo.resolve(), str(repo))
    reads = [(p, 1, mid), (p, mid + 2, f["end"])]  # one line missing
    assert SEND not in hooks.fully_read_functions(cm, reads, repo.resolve(), str(repo))


def test_bash_read_commands():
    r = hooks._bash_reads("cat a.py && sed -n '10,20p' b.py | head -n 5 c.py; Get-Content d.py -TotalCount 30")
    assert ("a.py", 1, None) in r and ("b.py", 10, 20) in r and ("c.py", 1, 5) in r and ("d.py", 1, 30) in r


# ---------- prompt hook ----------

def test_prompt_hook_injects_verified_notes(engine, repo):
    assert hooks.on_prompt({"prompt": "How does _send_gcode work?", "cwd": str(repo)}, engine) is None
    engine.remember([SEND_GCODE_CARD], repo)
    out = hooks.on_prompt({"prompt": "How does _send_gcode work?", "cwd": str(repo)}, engine)
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "UserPromptSubmit"
    assert "VERIFIED" in ctx["additionalContext"] and "No need to call the recall tool" in ctx["additionalContext"]
    assert hooks.on_prompt({"prompt": "/compact", "cwd": str(repo)}, engine) is None


# ---------- stop hook ----------

def test_stop_hook_asks_once_then_cards_are_observed(tmp_path, engine, repo):
    path = transcript(tmp_path, repo, [("Read", {"file_path": str(repo / "robot" / "robo.py")})])
    out = hooks.on_stop(stop_input(path, repo), engine)
    assert out["decision"] == "block"
    assert SEND in out["reason"] and INIT in out["reason"] and "remember" in out["reason"]
    assert 'question: "How does _send_gcode work?"' in out["reason"]

    # the agent's follow-up stop (stop_hook_active) and later stops in the same session: no repeat
    assert hooks.on_stop(stop_input(path, repo, active=True), engine) is None
    assert hooks.on_stop(stop_input(path, repo), engine) is None

    # the card the agent then saves is grounded as 'observed' (the hook saw the read)
    msg = engine.remember([SEND_GCODE_CARD], repo)
    nid = msg.split()[1]
    assert engine.backend.get_note(nid)["grounding"] == "observed"
    # a function nobody was seen reading stays 'claimed'
    nid2 = engine.remember([GREET_CARD], repo).split()[1]
    assert engine.backend.get_note(nid2)["grounding"] == "claimed"


def test_stop_hook_skips_functions_with_verified_cards(tmp_path, engine, repo):
    engine.remember([SEND_GCODE_CARD], repo)
    path = transcript(tmp_path, repo, [("Read", {"file_path": str(repo / "robot" / "robo.py")})])
    out = hooks.on_stop(stop_input(path, repo, session="s2"), engine)
    assert SEND not in out["reason"] and INIT in out["reason"]

    # card exists but the code changed since: ask again
    edit(repo, "robot/robo.py", "MAX_RETRIES = 3", "MAX_RETRIES = 4")
    out = hooks.on_stop(stop_input(path, repo, session="s3"), engine)
    assert SEND in out["reason"]


def test_stop_hook_quiet_when_nothing_read_or_capture_off(tmp_path, engine, repo, monkeypatch):
    path = transcript(tmp_path, repo, [("Grep", {"pattern": "x"})])
    assert hooks.on_stop(stop_input(path, repo), engine) is None
    path = transcript(tmp_path, repo, [("Read", {"file_path": str(repo / "robot" / "robo.py")})])
    monkeypatch.setenv("CODEKNOW_CAPTURE", "off")
    assert hooks.on_stop(stop_input(path, repo, session="s9"), engine) is None


def _git_repo(path, origin):
    for args in (["init", "-q"], ["remote", "add", "origin", origin]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


def test_hooks_find_the_repo_when_started_in_a_parent_folder(tmp_path, engine):
    """Codex in VS Code opened on ~/Candela, which is not a repo but holds lanforge-scripts and others."""
    parent = tmp_path / "work"
    proj = _git_repo(write_repo(parent / "proj"), "https://example.com/team/proj.git")
    _git_repo(write_repo(parent / "other"), "https://example.com/team/other.git")
    engine.remember([SEND_GCODE_CARD], proj)
    # the notes' repo is picked, and the named one when the prompt names it
    for prompt in ("How does _send_gcode work?", "In proj, how does _send_gcode work?"):
        out = hooks.on_prompt({"prompt": prompt, "cwd": str(parent)}, engine)
        assert "VERIFIED" in out["hookSpecificOutput"]["additionalContext"]
    # nothing known anywhere: quiet, without treating the whole parent folder as one project
    assert hooks.on_prompt({"prompt": "How does the parser work?", "cwd": str(parent)}, engine) is None

    # stop: the repo comes from the files the agent read
    path = transcript(tmp_path, proj, [("Read", {"file_path": str(proj / "robot" / "robo.py")})])
    out = hooks.on_stop(stop_input(path, parent, session="p1"), engine)
    assert INIT in out["reason"]
    # nothing read in any repo: quiet
    path = transcript(tmp_path, proj, [("Grep", {"pattern": "x"})])
    assert hooks.on_stop(stop_input(path, parent, session="p2"), engine) is None


def test_hook_process_never_fails(tmp_path):
    for event, payload in (("prompt", b"not json"), ("stop", b'{"transcript_path": "missing.jsonl"}')):
        r = subprocess.run([sys.executable, "-m", "codeknow.hooks", event], input=payload,
                           capture_output=True, timeout=60)
        assert r.returncode == 0 and r.stdout == b""


# ---------- installer ----------

def test_install_is_idempotent_and_keeps_other_hooks(tmp_path):
    s = tmp_path / ".claude" / "settings.json"
    s.parent.mkdir()
    s.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}))
    install(s)
    install(s)
    data = json.loads(s.read_text())
    stop_cmds = [h["command"] for e in data["hooks"]["Stop"] for h in e["hooks"]]
    assert stop_cmds.count("echo hi") == 1 and sum("codeknow.hooks stop" in c for c in stop_cmds) == 1
    assert any("codeknow.hooks prompt" in h["command"] for e in data["hooks"]["UserPromptSubmit"] for h in e["hooks"])
    assert data["model"] == "x"
    install(s, remove=True)
    data = json.loads(s.read_text())
    assert "UserPromptSubmit" not in data["hooks"] and data["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo hi"


def test_parse_codex_rollout(tmp_path, repo):
    """Codex rollout files: CommandExecution reads (relative to a file:/// cwd), FileChange edits, UserMessage."""
    cwd_uri = repo.resolve().as_uri()
    lines = [
        {"type": "session_meta", "payload": {"id": "x", "cwd": str(repo)}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "<environment_context>"}]}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "UserMessage", "content": [{"type": "text", "text": "How does _send_gcode work?"}]}}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "cwd": cwd_uri,
            "command": ["powershell.exe", "-Command", "Get-Content robot/robo.py"]}}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "cwd": cwd_uri, "command": ["bash", "-lc", "sed -n '1,2p' robot/serial_utils.py"]}}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                                              "arguments": json.dumps({"command": ["cat", "hello.py"],
                                                                       "workdir": str(repo)})}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "FileChange", "changes": {str(repo / "hello.py"): {"type": "update"}}}}},
    ]
    p = tmp_path / "rollout.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    t = hooks.parse_transcript(str(p))
    assert t["question"] == "How does _send_gcode work?"
    assert t["edits"] == [str(repo / "hello.py")]
    assert len(t["reads"]) == 3

    from codeknow.codemap import CodeMap
    cm = CodeMap(repo).build()
    read = hooks.fully_read_functions(cm, t["reads"], repo.resolve(), str(repo))
    assert SEND in read and INIT in read
    assert "robot/serial_utils.py::read_reply" not in read
