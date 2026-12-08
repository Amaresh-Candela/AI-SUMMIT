from codeknow.codemap import CodeMap, diff, key_parts
from codeknow.core import short
from codeknow.repo import normalize_remote

from conftest import edit

SEND = "robot/robo.py::RobotClass._send_gcode"


def key(root, sym):
    cm = CodeMap(root).build()
    return cm.detail(cm.resolve_symbol(sym))


def test_resolve_and_direct_deps(repo):
    cm = CodeMap(repo).build()
    assert cm.resolve_symbol("_send_gcode") == SEND
    assert cm.resolve_symbol("RobotClass._send_gcode") == SEND
    assert cm.resolve_symbol("robot.robo.RobotClass._send_gcode") == SEND
    d = cm.direct(SEND)
    assert d["callees_precise"] == {"robot/serial_utils.py::write", "robot/serial_utils.py::read_reply"}
    assert set(d["consts"]) == {"robot/robo.py::MAX_RETRIES", "robot/robo.py::RobotClass.RETRY_DELAY"}
    assert set(d["raises"]) == {"ControllerError", "TimeoutError"}
    assert "time" in d["deps"]
    assert cm.called_by(SEND) == ["robot/robo.py::RobotClass.move_to_coordinate"]
    loc = cm.location(SEND)
    assert loc[0] == "robot/robo.py" and loc[2] > loc[1]


def test_key_ignores_formatting_comments_docstrings(repo):
    before = key_parts(key(repo, SEND))
    edit(repo, "robot/robo.py", '"""Send one G-code line and wait for ok."""', '"""Totally new docstring."""')
    edit(repo, "robot/robo.py", "        if not line:\n", "\n        # comment\n        if not line:   \n")
    assert key_parts(key(repo, SEND)) == before


def test_key_detects_own_body_change(repo):
    old = key(repo, SEND)
    edit(repo, "robot/robo.py", 'if reply == "ok":', 'if reply in ("ok", "OK"):')
    new = key(repo, SEND)
    assert diff(old, new, short) == ["its own code changed"]


def test_key_detects_constant_change(repo):
    old = key(repo, SEND)
    edit(repo, "robot/robo.py", "MAX_RETRIES = 3", "MAX_RETRIES = 5")
    ch = diff(old, key(repo, SEND), short)
    assert ch == ["constant MAX_RETRIES changed: 3 -> 5"]


def test_key_detects_class_attribute_change(repo):
    old = key(repo, SEND)
    edit(repo, "robot/robo.py", "RETRY_DELAY = 0.05", "RETRY_DELAY = 0.5")
    assert diff(old, key(repo, SEND), short) == ["constant RobotClass.RETRY_DELAY changed: 0.05 -> 0.5"]


def test_key_detects_callee_change_two_levels_down(repo):
    old = key(repo, "move_to_coordinate")
    edit(repo, "robot/serial_utils.py", "port.write(data.encode())", "port.write(data.encode('ascii'))")
    ch = diff(old, key(repo, "move_to_coordinate"), short)
    assert ch == ["called function write changed"]


def test_unrelated_change_does_not_affect_key(repo):
    before = key_parts(key(repo, SEND))
    edit(repo, "robot/robo.py", "    def move_to_coordinate(self, x, y):",
         "    def home(self):\n        return self._send_gcode('G28')\n\n    def move_to_coordinate(self, x, y):")
    edit(repo, "hello.py", '"Hello"', '"Hi"')
    assert key_parts(key(repo, SEND)) == before


def test_config_file_change_detected(repo):
    old = key(repo, "RobotClass.__init__")
    assert "config/robot.yaml" in old["configs"]
    edit(repo, "config/robot.yaml", "speed.max: 200", "speed.max: 150")
    assert diff(old, key(repo, "RobotClass.__init__"), short) == ["config file config/robot.yaml changed"]
    # comments-only edit in config is ignored
    old = key(repo, "RobotClass.__init__")
    edit(repo, "config/robot.yaml", "# robot settings", "# robot settings v2")
    assert diff(old, key(repo, "RobotClass.__init__"), short) == []


def test_dynamic_code_fails_safe(repo):
    (repo / "dyn.py").write_text("def run(name):\n    return getattr(obj, name)()\n\ndef other():\n    return 1\n")
    old = key(repo, "run")
    assert old["dynamic"]
    edit(repo, "dyn.py", "return 1", "return 2")  # unrelated function in same module
    assert "dynamic module" in " ".join(diff(old, key(repo, "run"), short))


def test_normalize_remote():
    a = normalize_remote("git@github.com:Acme/Robot-Lab.git")
    b = normalize_remote("https://user@github.com/acme/robot-lab")
    c = normalize_remote("ssh://git@github.com:22/acme/robot-lab.git")
    assert a == b == c == "github.com/acme/robot-lab"
