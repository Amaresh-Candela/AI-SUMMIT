"""The plugin launcher (codeknow-plugin/plugins/codeknow/launch.py): server link choice and Codex rules."""
import importlib.util
import json
from pathlib import Path

import pytest

LAUNCH = Path(__file__).resolve().parents[2] / "codeknow-plugin" / "plugins" / "codeknow" / "launch.py"
pytestmark = pytest.mark.skipif(not LAUNCH.exists(), reason="plugin folder not next to codeknow")


@pytest.fixture
def launch(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    spec = importlib.util.spec_from_file_location("ck_launch", LAUNCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_server_choice(launch, monkeypatch, tmp_path):
    home = Path(launch._codeknow_home())
    assert launch.choose_server() == launch.TEAM_SERVER                      # nothing configured
    _write(home / "config.json", {"server": "http://mine:8765/k/abc"})
    assert launch.choose_server() == "http://mine:8765/k/abc"                # the user's own link wins
    _write(home / "plugin_state.json", {"server": "http://mine:8765/k/abc"})
    assert launch.choose_server() == launch.TEAM_SERVER                      # an old plugin link is replaced
    monkeypatch.setenv("CODEKNOW_SERVER", "http://env:1/k/x")
    assert launch.choose_server() == "http://env:1/k/x"                      # the environment wins over all


def test_live_server_falls_back_to_the_link_that_answers(launch, monkeypatch):
    home = Path(launch._codeknow_home())
    _write(home / "config.json", {"server": "http://mine:8765/k/abc"})
    alive = {launch.TEAM_SERVER}
    monkeypatch.setattr(launch, "_answers", lambda url, timeout=2.0: url in alive)
    assert launch.choose_live_server() == launch.TEAM_SERVER        # user's link is down, built-in answers
    alive = {"http://mine:8765/k/abc", launch.TEAM_SERVER}
    assert launch.choose_live_server() == "http://mine:8765/k/abc"  # user's link answers: it wins
    alive = set()
    assert launch.choose_live_server() == "http://mine:8765/k/abc"  # nothing answers: normal choice
    monkeypatch.setenv("CODEKNOW_SERVER", "http://env:1/k/x")
    alive = {launch.TEAM_SERVER}
    assert launch.choose_live_server() == "http://env:1/k/x"         # the environment is never overridden


def test_save_server_keeps_user_link(launch):
    from codeknow import config
    config.set_setting("server", "http://mine:8765/k/abc")
    launch.save_server(launch.choose_server())
    assert config.file_settings()["server"] == "http://mine:8765/k/abc"


def test_codex_rules_block_is_added_once_and_keeps_user_text(launch, tmp_path):
    agents = tmp_path / "codex" / "AGENTS.md"
    agents.parent.mkdir(parents=True)
    agents.write_text("# My rules\nUse tabs.\n", encoding="utf-8")
    launch.codex_rules()
    launch.codex_rules()
    text = agents.read_text(encoding="utf-8")
    assert text.startswith("# My rules\nUse tabs.")
    assert text.count(launch.AGENTS_START) == 1 and "codeknow `recall` tool" in text
    agents.write_text(text.replace("## codeknow", "## old codeknow") + "\nAfter.\n", encoding="utf-8")
    launch.codex_rules()
    text = agents.read_text(encoding="utf-8")
    assert "## old codeknow" not in text and text.rstrip().endswith("After.")
