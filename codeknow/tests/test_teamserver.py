"""Two developers on two machines (separate checkouts, separate local caches) share one team server."""

import subprocess

import httpx
import pytest
from starlette.testclient import TestClient

from codeknow.backend import LocalBackend, RemoteBackend
from codeknow.core import NOTHING, Engine
from codeknow.store import Store
from codeknow.teamserver import create_app

from conftest import FakeEmbedder, GREET_CARD, SEND_GCODE_CARD, edit, write_repo

SECRET = "test-secret-abc123"
REMOTE = "git@github.com:acme/robot-lab.git"


def checkout(path):
    write_repo(path)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", REMOTE], check=True)
    return path


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEKNOW_MIN_SIMILARITY", "0.45")
    app = create_app(LocalBackend(Store(tmp_path / "server.db"), FakeEmbedder()), secret=SECRET, write_limit=50)
    return TestClient(app)


def dev(tmp_path, server, name):
    remote = RemoteBackend(f"http://testserver/k/{SECRET}", client=server)
    return Engine(remote, cache=Store(tmp_path / f"{name}-cache.db")), checkout(tmp_path / name)


def test_dev2_reuses_dev1_knowledge(tmp_path, server):
    dev1, repo1 = dev(tmp_path, server, "asha")
    dev2, repo2 = dev(tmp_path, server, "ravi")

    assert dev1.recall("How does _send_gcode work?", repo1) == NOTHING
    out = dev1.remember([SEND_GCODE_CARD], repo1, question="How does _send_gcode work?")
    assert out.startswith("Saved n_"), out

    # Ravi, other machine, other checkout of the same repo, different wording
    hit = dev2.recall("how does the robot send one G-code line to the controller", repo2)
    assert "VERIFIED" in hit and "_send_gcode" in hit and "MAX_RETRIES" in hit

    # Ravi's checkout has a different constant -> partial for Ravi only
    edit(repo2, "robot/robo.py", "MAX_RETRIES = 3", "MAX_RETRIES = 5")
    hit2 = dev2.recall("how does _send_gcode work", repo2)
    assert "PARTIAL" in hit2 and "MAX_RETRIES changed: 3 -> 5" in hit2
    hit1 = dev1.recall("how does _send_gcode work", repo1)
    assert "VERIFIED: code unchanged" in hit1

    stats = dev1.stats_text(repo1)
    assert "team server" in stats and "served_verified" in stats


def test_other_repos_do_not_see_notes(tmp_path, server):
    dev1, repo1 = dev(tmp_path, server, "asha")
    dev1.remember([GREET_CARD], repo1)
    other = write_repo(tmp_path / "other")
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    subprocess.run(["git", "-C", str(other), "remote", "add", "origin", "https://github.com/acme/other"], check=True)
    dev2 = Engine(RemoteBackend(f"http://testserver/k/{SECRET}", client=server), cache=Store(tmp_path / "c2.db"))
    assert dev2.recall("What does greet do?", other) == NOTHING


def test_flag_is_shared(tmp_path, server):
    dev1, repo1 = dev(tmp_path, server, "asha")
    dev2, repo2 = dev(tmp_path, server, "ravi")
    nid = dev1.remember([GREET_CARD], repo1).split()[1]
    assert "Flagged" in dev2.flag(nid, "wrong return value")
    assert dev1.recall("What does greet do?", repo1) == NOTHING


def test_wrong_secret_and_bad_requests(server):
    assert server.post("/k/wrong/rpc/stats", json={}).status_code == 404
    assert server.post(f"/k/{SECRET}/rpc/drop_tables", json={}).status_code == 404
    assert server.post(f"/k/{SECRET}/rpc/set_status", json={"note_id": "n_1", "status": "active"}).status_code == 400
    assert server.post(f"/k/{SECRET}/rpc/save_note", json={"repo_id": "r", "note": {"kind": "evil"},
                                                            "targets": [], "texts": []}).status_code == 400
    assert server.get(f"/k/{SECRET}/health").json()["ok"] is True


def test_write_rate_limit(tmp_path):
    app = create_app(LocalBackend(Store(tmp_path / "s.db"), FakeEmbedder()), secret=SECRET, write_limit=3)
    c = TestClient(app)
    codes = [c.post(f"/k/{SECRET}/rpc/flag", json={"note_id": "n_x", "reason": "r"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_server_down_fails_safe(tmp_path):
    repo = checkout(tmp_path / "asha")
    eng = Engine(RemoteBackend("http://127.0.0.1:9/k/nope", client=httpx.Client(timeout=1)),
                 cache=Store(tmp_path / "c.db"))
    out = eng.recall("How does greet work?", repo)
    assert out.startswith(NOTHING) and "unreachable" in out
    assert "NOT SAVED" in eng.remember([GREET_CARD], repo)
