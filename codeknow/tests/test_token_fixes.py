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
