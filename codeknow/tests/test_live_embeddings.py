"""Runs against a real Ollama server. Skipped unless CODEKNOW_OLLAMA_URL is set and reachable."""

import os

import pytest

from codeknow.backend import LocalBackend
from codeknow.core import NOTHING, Engine
from codeknow.embed import Embedder
from codeknow.store import Store

from conftest import GREET_CARD, SEND_GCODE_CARD

URL = os.environ.get("CODEKNOW_OLLAMA_URL")


@pytest.fixture
def live_engine(tmp_path):
    if not URL:
        pytest.skip("CODEKNOW_OLLAMA_URL not set")
    emb = Embedder(URL)
    if emb.embed(["ping"]) is None:
        pytest.skip(f"embedding server unreachable: {emb.last_error}")
    return Engine(LocalBackend(Store(tmp_path / "kb.db"), emb))


def test_semantic_recall_without_symbol_names(live_engine, repo, monkeypatch):
    monkeypatch.delenv("CODEKNOW_MIN_SIMILARITY", raising=False)
    out = live_engine.remember([SEND_GCODE_CARD, GREET_CARD], repo, question="How does move_to_coordinate work?")
    assert "keyword search only" not in out
    hit = live_engine.recall("Explain how commands are sent to the robot", repo)
    assert "VERIFIED" in hit and "_send_gcode" in hit
    assert live_engine.recall("How do I set up a database connection pool?", repo) == NOTHING
    assert live_engine.recall("Write a unit test for the login page", repo) == NOTHING
