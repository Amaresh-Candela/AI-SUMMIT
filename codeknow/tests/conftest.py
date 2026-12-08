import hashlib
import re
import textwrap
from pathlib import Path

import numpy as np
import pytest

from codeknow.backend import LocalBackend
from codeknow.core import Engine
from codeknow.store import Store

FILES = {
    "hello.py": '''
        GREETING = "Hello"

        def greet(name="World"):
            return f"{GREETING}, {name}!"

        if __name__ == "__main__":
            print(greet())
    ''',
    "robot/__init__.py": "",
    "robot/serial_utils.py": '''
        def write(port, data):
            port.write(data.encode())

        def read_reply(port, timeout):
            return port.readline(timeout).strip()
    ''',
    "robot/config_loader.py": '''
        def load(path):
            with open(path) as fh:
                return dict(line.split(": ", 1) for line in fh if ": " in line)
    ''',
    "robot/robo.py": '''
        import time
        from robot import serial_utils
        from robot.config_loader import load

        MAX_RETRIES = 3
        CONFIG_FILE = "config/robot.yaml"


        class ControllerError(Exception):
            pass


        class RobotClass:
            RETRY_DELAY = 0.05

            def __init__(self, port):
                self.port = port
                self.last_cmd = None
                self.settings = load(CONFIG_FILE)

            def _send_gcode(self, line, timeout=2.0):
                """Send one G-code line and wait for ok."""
                if not line:
                    return True
                for _ in range(MAX_RETRIES):
                    serial_utils.write(self.port, line + "\\n")
                    reply = serial_utils.read_reply(self.port, timeout)
                    if reply == "ok":
                        self.last_cmd = line
                        return True
                    if reply.startswith("error:"):
                        raise ControllerError(reply)
                    time.sleep(self.RETRY_DELAY)
                raise TimeoutError("No ack from controller after 3 retries")

            def move_to_coordinate(self, x, y):
                return self._send_gcode(f"G1 X{x} Y{y}")
    ''',
    "config/robot.yaml": '''
        # robot settings
        speed.max: 200
        serial.baud: 115200
    ''',
}


def write_repo(root: Path) -> Path:
    for rel, content in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
    return root


def edit(root: Path, rel: str, old: str, new: str) -> None:
    p = root / rel
    text = p.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {rel}"
    p.write_text(text.replace(old, new), encoding="utf-8")


class FakeEmbedder:
    """Deterministic bag-of-words vectors: similar wording -> high cosine."""
    model = "fake-bow"

    def embed(self, texts, kind="doc"):
        out = []
        for t in texts:
            v = np.zeros(512, dtype=np.float32)
            for w in re.findall(r"[a-z0-9]+", t.lower().replace("_", " ")):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 512] += 1
            n = np.linalg.norm(v)
            out.append(v / n if n else v)
        return out


@pytest.fixture
def repo(tmp_path):
    return write_repo(tmp_path / "proj")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never touch the real ~/.codeknow (config, observed reads, session state)."""
    monkeypatch.setenv("CODEKNOW_HOME", str(tmp_path / "home"))
    for var in ("CODEKNOW_SERVER", "CODEKNOW_CAPTURE", "CODEKNOW_DB"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEKNOW_MIN_SIMILARITY", "0.45")
    monkeypatch.setenv("CODEKNOW_AUTHOR", "tester")
    return Engine(LocalBackend(Store(tmp_path / "kb.db"), FakeEmbedder()))


SEND_GCODE_CARD = {
    "kind": "function",
    "symbols": ["RobotClass._send_gcode"],
    "purpose": "Sends one G-code line to the robot controller and waits for an 'ok' acknowledgement.",
    "inputs": "line: one G-code command without newline; timeout: seconds to wait per attempt (default 2.0)",
    "returns": "True when acknowledged (or when line is empty). Never returns False.",
    "steps": [
        "If line is empty, return True without sending.",
        "Up to MAX_RETRIES times: write line + newline with serial_utils.write, then read_reply with the timeout.",
        "Reply 'ok': store line in self.last_cmd and return True.",
        "Reply starting with 'error:': raise ControllerError immediately (no retry).",
        "Otherwise sleep RETRY_DELAY and retry.",
        "After all retries: raise TimeoutError.",
    ],
    "branches": "empty line; ok reply; error: reply; no reply",
    "side_effects": "serial writes; sleeps between retries",
    "errors_raised": "ControllerError(reply) on 'error:' reply; TimeoutError('No ack from controller after 3 retries')",
    "state": "reads self.port; writes self.last_cmd",
    "not_covered": "serial_utils buffering details",
}

GREET_CARD = {
    "kind": "function",
    "symbols": ["greet"],
    "purpose": "Builds a greeting string.",
    "inputs": "name: str, default 'World'",
    "returns": "'<GREETING>, <name>!' e.g. 'Hello, World!'",
    "steps": ["Format GREETING and name into '{GREETING}, {name}!'", "Return it"],
    "branches": "none",
    "side_effects": "none",
    "errors_raised": "none",
    "state": "none",
    "not_covered": "none",
}
