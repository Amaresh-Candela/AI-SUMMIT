"""What a changed note shows: only changes the note or the question is about, a stale card as one line,
never a wall of CHANGED lines (the lf_interop_youtube.py main() case)."""
import textwrap
from pathlib import Path

from codeknow import config
from codeknow.codemap import changes, key_parts
from codeknow.core import display_names

from conftest import edit

APP = {
    "app/__init__.py": "",
    "app/util.py": '''
        import logging
        logger = logging.getLogger(__name__)

        def format_rows(rows):
            return [str(r) for r in rows]

        def make_report(health):
            return format_rows([health])
    ''',
    "app/teams.py": '''
        import logging
        logger = logging.getLogger(__name__)

        class Teams:
            def start(self):
                return "teams up"

            def stop(self):
                return "teams down"
    ''',
    "app/zoom.py": '''
        class Zoom:
            def start(self):
                return "zoom up"

            def stop(self):
                return "zoom down"
    ''',
    "app/youtube.py": '''
        from app import util

        BUFFER_LIMIT = 5
        C1 = 1
        C2 = 2
        C3 = 3
        C4 = 4
        C5 = 5
        C6 = 6
        C7 = 7
        C8 = 8


        class Youtube:
            def __init__(self, url):
                self.url = url

            def start(self):
                return self.url

            def stop(self):
                return None


        def main(player):
            player.start()
            health = BUFFER_LIMIT
            player.stop()
            return util.make_report(health)


        def busy():
            return C1 + C2 + C3 + C4 + C5 + C6 + C7 + C8
    ''',
}

MAIN_CARD = {
    "purpose": "Run one YouTube test: start the player, read buffer health, stop, build the report.",
    "steps": "player.start(); health = BUFFER_LIMIT; player.stop(); return util.make_report(health)",
}


def write_app(root: Path) -> Path:
    for rel, content in APP.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
    return root


def saved_note(engine, root, symbol, kind="function", body=None):
    ctx = engine.context(root)
    sid = ctx.cm.resolve_symbol(symbol)
    detail = ctx.cm.detail(sid)
    return {"note_id": "n_00000001", "kind": kind, "title": symbol, "body": body or MAIN_CARD,
            "status": "active", "issues": [], "reuse_count": 0, "grounding": "claimed", "author_label": "dev1",
            "targets": [{"symbol": sid, "path": sid.split("::")[0], "detail": detail, "key_parts": key_parts(detail)}]}


def test_guessed_same_name_calls_do_not_change_the_state(engine, tmp_path):
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "main")
    edit(root, "app/teams.py", '"teams down"', '"teams off"')
    edit(root, "app/zoom.py", '"zoom up"', '"zoom on"')
    v = engine.verify(engine.context(root), note)
    assert v["state"] == "verified"
    assert not v["changes"]
    assert "app/teams.py (1)" in v["background"][note["targets"][0]["symbol"]]
    text = engine._render_note(engine.context(root), note, v)
    assert "    CHANGED (" not in text and text.count("ALSO CHANGED") == 1


def test_direct_call_the_note_names_is_shown(engine, tmp_path):
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "main")
    edit(root, "app/util.py", "return format_rows([health])", "return format_rows([health, health])")
    v = engine.verify(engine.context(root), note)
    assert v["state"] == "partial"
    assert v["changes"][note["targets"][0]["symbol"]] == ["called function make_report changed (app/util.py L7-8)"]


def test_deeper_change_shown_only_when_the_question_is_about_it(engine, tmp_path):
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "main")
    edit(root, "app/util.py", "[str(r) for r in rows]", "[repr(r) for r in rows]")
    ctx = engine.context(root)
    sym = note["targets"][0]["symbol"]
    quiet = engine.verify(ctx, note, "how does the youtube test start the player?")
    assert quiet["state"] == "verified" and "format_rows" not in str(quiet["changes"])
    asked = engine.verify(ctx, note, "how are the report rows formatted?")
    assert asked["state"] == "partial"
    assert asked["changes"][sym] == ["called function format_rows changed (app/util.py L4-5)"]


def test_own_code_plus_many_dependencies_is_one_out_of_date_line(engine, tmp_path):
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "busy", body={"purpose": "sum of C1..C8", "steps": "C1+C2+C3+C4+C5+C6+C7+C8"})
    for i in range(1, 9):
        edit(root, "app/youtube.py", f"C{i} = {i}\n", f"C{i} = {i * 10}\n")
    edit(root, "app/youtube.py", "return C1 + C2", "return 0 + C1 + C2")
    ctx = engine.context(root)
    v = engine.verify(ctx, note)
    assert v["state"] == "stale"
    text = engine._render_note(ctx, note, v)
    assert "OUT OF DATE" in text and "CHANGED" not in text and len(text.splitlines()) == 2


def test_changed_lines_are_capped(engine, tmp_path, monkeypatch):
    monkeypatch.setattr("codeknow.core.STALE_CORE_CHANGES", 99)
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "busy", body={"purpose": "sum", "steps": "C1 C2 C3 C4 C5 C6 C7 C8"})
    for i in range(1, 9):
        edit(root, "app/youtube.py", f"C{i} = {i}\n", f"C{i} = {i * 10}\n")
    ctx = engine.context(root)
    v = engine.verify(ctx, note)
    text = engine._render_note(ctx, note, v)
    assert text.count("    CHANGED (busy)") == 6
    assert "ALSO CHANGED (busy), not described by this note: 2 more in code it uses directly" in text
    assert engine._render_note(ctx, note, v, full=True).count("CHANGED") == 8


def test_fact_depends_on_its_subjects_own_code_only(engine, tmp_path):
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "main", kind="fact", body={"statement": "main runs one YouTube test"})
    edit(root, "app/util.py", "return format_rows([health])", "return format_rows([health, health])")
    assert engine.verify(engine.context(root), note)["state"] == "verified"
    edit(root, "app/youtube.py", "health = BUFFER_LIMIT", "health = BUFFER_LIMIT + 1")
    assert engine.verify(engine.context(root), note)["state"] == "partial"


def test_same_text_constant_is_not_a_change_and_names_are_told_apart():
    old = {"fn": "a", "consts": {"a/x.py::logger": {"h": "1", "v": "logging.getLogger(__name__)"},
                                 "a/y.py::LIMIT": {"h": "1", "v": "3"}}}
    new = {"fn": "a", "consts": {"a/x.py::logger": {"h": "2", "v": "logging.getLogger(__name__)"},
                                 "a/y.py::LIMIT": {"h": "2", "v": "5"}}}
    assert [c["key"] for c in changes(old, new)] == ["a/y.py::LIMIT"]
    assert display_names(["a/x.py::logger", "b/y.py::logger", "a/x.py::LIMIT"]) == {
        "a/x.py::logger": "x.logger", "b/y.py::logger": "y.logger", "a/x.py::LIMIT": "LIMIT"}


def test_reply_never_exceeds_the_budget(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEKNOW_BUDGET_CHARS", "1500")
    root = write_app(tmp_path / "app_repo")
    note = saved_note(engine, root, "main", body=dict(MAIN_CARD, steps="x " * 5000))
    ctx = engine.context(root)
    v = engine.verify(ctx, note)
    text, served = engine._render(ctx, {note["note_id"]: note}, [(note["note_id"], v)])
    assert served and len(text) < config.budget_chars() + 600
    assert "note cut for length" in text
