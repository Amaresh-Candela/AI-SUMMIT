"""Fixes from the token benchmark on lanforge-scripts (Claude re-read and re-saved notes it was given)."""
import copy
import textwrap
import time

from codeknow import hooks
from codeknow.codemap import CodeMap

from conftest import GREET_CARD, SEND_GCODE_CARD

SEND = "robot/robo.py::RobotClass._send_gcode"


# ---------- runtime imports: importlib.import_module("folder-with-dash.mod") ----------

def _write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


def test_import_module_aliases_resolve_inherited_methods(tmp_path):
    root = tmp_path / "lf"
    _write(root, "py-json/LANforge/lfcli_base.py", '''
        class LFCliBase:
            def json_get(self, url):
                return {"url": url}
    ''')
    _write(root, "py-json/realm.py", '''
        import importlib
        lfcli_base = importlib.import_module("py-json.LANforge.lfcli_base")
        LFCliBase = lfcli_base.LFCliBase

        class Realm(LFCliBase):
            pass
    ''')
    _write(root, "py-scripts/yt.py", '''
        import importlib
        realm = importlib.import_module("py-json.realm")
        Realm = realm.Realm

        class Youtube(Realm):
            def check(self):
                return self.json_get("/generic/x")
    ''')
    cm = CodeMap(root).build()
    d = cm.direct(cm.resolve_symbol("Youtube.check"))
    assert d["callees_precise"] == {"py-json/LANforge/lfcli_base.py::LFCliBase.json_get"}
    assert not d["consts"]  # the alias lines are imports, not constants the function depends on


# ---------- no re-save of a card that still matches the code ----------

def test_resaving_a_verified_card_keeps_it_and_counts_a_reuse(engine, repo):
    first = engine.remember([SEND_GCODE_CARD], repo)
    nid = first.split()[1]
    again = copy.deepcopy(SEND_GCODE_CARD)
    again["purpose"] = "Sends a G-code line and waits for ok (re-read by a second agent)."
    out = engine.remember([again], repo)
    assert out.startswith(f"Kept {nid}") and "nothing new was saved" in out
    note = engine.backend.get_note(nid)
    assert note["status"] == "active" and note["reuse_count"] == 1
    assert "re-read by a second agent" not in engine.recall("how does _send_gcode work", repo)


def test_a_flagged_card_can_be_replaced(engine, repo):
    nid = engine.remember([GREET_CARD], repo).split()[1]
    engine.flag(nid, "wrong return value")
    out = engine.remember([GREET_CARD], repo)
    assert out.startswith("Saved n_")


# ---------- 'does not' field, compact injection, rules ----------

def test_does_not_is_rendered_right_after_branches(engine, repo):
    card = dict(GREET_CARD, does_not="does not validate name; does not print")
    engine.remember([card], repo)
    hit = engine.recall("What does the greet function return?", repo)
    assert "does NOT: does not validate name; does not print" in hit
    assert hit.index("branches:") < hit.index("does NOT:") < hit.index("errors raised:")
    assert "Do not call remember for functions that have a VERIFIED card" in hit


def test_compact_render_drops_reference_fields(engine, repo):
    engine.remember([SEND_GCODE_CARD], repo)
    full = engine.recall("how does _send_gcode work", repo)
    short = engine.recall("how does _send_gcode work", repo, compact=True)
    assert "signature:" in full and "signature:" not in short
    assert "state read/written:" not in short and "called by:" not in short
    assert "steps:" in short and "errors raised:" in short and "Not covered:" in short
    assert len(short) < len(full)


def test_prompt_hook_injects_compact_cards(engine, repo):
    engine.remember([SEND_GCODE_CARD], repo)
    out = hooks.on_prompt({"prompt": "How does _send_gcode handle errors?", "cwd": str(repo)}, engine)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "VERIFIED" in text and "signature:" not in text and "Cards shortened" in text


# ---------- tokens-saved estimate ----------

def test_tokens_saved_counts_only_the_code_a_note_stands_in_for(engine, repo):
    engine.remember([SEND_GCODE_CARD], repo)
    engine.recall("how does _send_gcode work", repo)
    ev = {r["event"]: r["t"] for r in engine.backend.stats(None)["events"]}
    code = (repo / "robot/robo.py").read_text() + (repo / "robot/serial_utils.py").read_text()
    assert 0 < ev["served_verified"] <= len(code) // 4 + 5


# ---------- prompt hook time budget ----------

def test_slow_prompt_hook_gives_up_within_budget_and_warms_in_background(monkeypatch, repo):
    started = []
    monkeypatch.setenv("CODEKNOW_HOOK_BUDGET", "0.3")
    monkeypatch.setattr(hooks, "on_prompt", lambda data: time.sleep(5))
    monkeypatch.setattr(hooks, "_start_warm", lambda cwd: started.append(cwd))
    t = time.time()
    box = hooks._prompt_within_budget({"prompt": "how does x work", "cwd": str(repo)})
    assert box.get("timeout") and "out" not in box
    assert time.time() - t < 2 and started == [str(repo)]


def test_warm_builds_the_code_map_cache(repo):
    hooks.warm(str(repo))
    from codeknow import config
    from codeknow.store import Store
    st = repo / "robot/robo.py"
    stat = st.stat()
    assert Store(config.db_path()).file_cache_get(str(repo.resolve()), "robot/robo.py",
                                                  stat.st_mtime_ns, stat.st_size) is not None


# ---------- howto notes ----------

HOWTO = {
    "kind": "howto",
    "symbols": ["RobotClass.move_to_coordinate", "RobotClass._send_gcode"],
    "goal": "send a new kind of motion command to the robot",
    "steps": ["Format the G-code line", "Call self._send_gcode(line) and return its result"],
    "api": "_send_gcode(line, timeout=2.0): writes line, waits for 'ok', retries MAX_RETRIES times, "
           "raises ControllerError on 'error:' and TimeoutError when nothing answers",
    "example": "RobotClass.move_to_coordinate",
    "pitfalls": "do not add the newline yourself; _send_gcode appends it",
}


def test_howto_is_saved_served_and_checked_against_code(engine, repo):
    out = engine.remember([HOWTO], repo)
    assert out.startswith("Saved n_") and "How to send a new kind of motion command" in out
    hit = engine.recall("how to send a new motion command to the robot?", repo)
    assert "how-to (follow these steps" in hit and "pitfalls: do not add the newline" in hit
    from conftest import edit
    edit(repo, "robot/robo.py", 'f"G1 X{x} Y{y}"', 'f"G0 X{x} Y{y}"')
    hit = engine.recall("how to send a new motion command to the robot?", repo)
    assert "PARTIAL" in hit and "how-to (follow" not in hit


def test_howto_requires_api_and_pitfalls(engine, repo):
    bad = {k: v for k, v in HOWTO.items() if k not in ("api", "pitfalls")}
    out = engine.remember([bad], repo)
    assert "NOT SAVED" in out and "api" in out and "pitfalls" in out


# ---------- capped capture in the Stop hook ----------

def _transcript(tmp_path, repo, reads, prompt="How does the robot send commands?", extra=()):
    import json
    lines = [{"type": "user", "message": {"role": "user", "content": prompt}}]
    for rel in reads:
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(repo / rel)}}]}})
    lines += list(extra)
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    return str(p)


def _stop(path, repo, session):
    return {"session_id": session, "transcript_path": path, "cwd": str(repo), "stop_hook_active": False}


def test_stop_hook_asks_nothing_after_reusing_notes(tmp_path, engine, repo):
    injected = {"type": "attachment", "attachment": {"type": "hook_additional_context", "content":
                "[codeknow] Saved knowledge for this repo...\nVERIFIED: code unchanged"}}
    path = _transcript(tmp_path, repo, ["robot/robo.py"], extra=[injected])
    assert hooks.on_stop(_stop(path, repo, "reuse"), engine) is None


def test_stop_hook_asks_for_at_most_three_cards_named_first(tmp_path, engine, repo, monkeypatch):
    monkeypatch.setattr(hooks, "MAX_ASK", 2)
    path = _transcript(tmp_path, repo, ["robot/robo.py", "robot/config_loader.py"],
                       prompt="what does load do with the config file?")
    reason = hooks.on_stop(_stop(path, repo, "cap"), engine)["reason"]
    asked = [l.strip() for l in reason.splitlines() if l.startswith("    ")]
    assert len(asked) == 2 and asked[0] == "robot/config_loader.py::load"   # named in the question: first
    assert asked[1] == SEND                                                 # then the largest


def test_stop_hook_asks_for_one_howto_after_studying_several_functions(tmp_path, engine, repo, monkeypatch):
    monkeypatch.setattr(hooks, "HOWTO_MIN_FUNCS", 3)
    path = _transcript(tmp_path, repo, ["robot/robo.py", "robot/config_loader.py"])
    reason = hooks.on_stop(_stop(path, repo, "howto"), engine)["reason"]
    assert "ONE `howto` note" in reason and "api (each library call used" in reason
    # fewer functions read than the threshold: no howto
    path = _transcript(tmp_path, repo, ["robot/robo.py"])
    reason = hooks.on_stop(_stop(path, repo, "howto2"), engine)["reason"]
    assert "howto" not in reason


def test_howto_keeps_its_example_when_a_library_symbol_is_unknown(engine, repo):
    note = dict(HOWTO, symbols=["RobotClass.move_to_coordinate", "nolib.NoSuchThing", "RobotClass"])
    out = engine.remember([note], repo)
    assert out.startswith("Saved n_") and "not linked (not found in this repo): nolib.NoSuchThing" in out
    bad = dict(HOWTO, symbols=["nolib.NoSuchThing"])
    assert "NOT SAVED" in engine.remember([bad], repo)


def test_class_names_resolve_to_the_class(repo):
    cm = CodeMap(repo).build()
    assert cm.resolve_symbol("RobotClass") == "robot/robo.py::RobotClass.__init__"
    assert cm.resolve_symbol("robo.RobotClass") == "robot/robo.py::RobotClass.__init__"


def test_module_logger_is_not_a_required_mention(engine, repo):
    from conftest import edit
    edit(repo, "hello.py", 'GREETING = "Hello"', 'import logging\nlogger = logging.getLogger(__name__)\nGREETING = "Hello"')
    edit(repo, "hello.py", '    return f"{GREETING}, {name}!"', '    logger.debug("greet")\n    return f"{GREETING}, {name}!"')
    out = engine.remember([GREET_CARD], repo)
    assert out.startswith("Saved n_") and "INCOMPLETE" not in out


def test_file_and_method_name_resolve_without_the_class(repo):
    cm = CodeMap(repo).build()
    assert cm.resolve_symbol("robot/robo.py::_send_gcode") == SEND


def test_ambiguous_name_hint_lists_methods_too(tmp_path):
    root = tmp_path / "amb"
    _write(root, "a.py", "def generate_report():\n    return 1\n")
    _write(root, "b.py", "def generate_report():\n    return 2\n")
    _write(root, "c.py", "class T:\n    def generate_report(self):\n        return 3\n")
    cm = CodeMap(root).build()
    import pytest
    from codeknow.codemap import SymbolNotFound
    with pytest.raises(SymbolNotFound) as e:
        cm.resolve_symbol("generate_report")
    assert "c.py::T.generate_report" in e.value.candidates


def test_team_server_accepts_howto_notes():
    from codeknow.teamserver import _validate
    err = _validate("save_note", {"note": {"kind": "howto", "body": {}}, "targets": []})
    assert err != "bad note kind"


def test_howto_is_served_first_even_when_cards_fill_the_budget(engine, repo, monkeypatch):
    engine.remember([SEND_GCODE_CARD], repo)
    engine.remember([HOWTO], repo)
    monkeypatch.setenv("CODEKNOW_BUDGET_CHARS", "1200")
    hit = engine.recall("how to send a new motion command to the robot with _send_gcode?", repo)
    assert "how-to (follow" in hit
