import copy

from codeknow.core import NOTHING

from conftest import GREET_CARD, SEND_GCODE_CARD, edit


def test_miss_returns_tiny_message(engine, repo):
    assert engine.recall("How does greet work?", repo) == NOTHING
    assert engine.recall("hi", repo) == NOTHING


def test_hello_world_flow(engine, repo):
    out = engine.remember([GREET_CARD], repo, question="What does greet do?")
    assert out.startswith("Saved n_") and "INCOMPLETE" not in out

    # Dev 2, different wording, unchanged code -> verified
    hit = engine.recall("What does the greet function return?", repo)
    assert "VERIFIED" in hit and "greet" in hit and "Hello, World!" in hit
    assert "signature: greet(name='World')" in hit

    # constant changes -> partial, names the constant
    edit(repo, "hello.py", 'GREETING = "Hello"', 'GREETING = "Hi"')
    hit = engine.recall("What does the greet function return?", repo)
    assert "PARTIAL" in hit and "constant GREETING changed: 'Hello' -> 'Hi'" in hit

    # function deleted -> note outdated and not served
    (repo / "hello.py").write_text('GREETING = "Hi"\nprint(GREETING)\n')
    assert engine.recall("What does the greet function return?", repo) == NOTHING


def test_card_validation_marks_incomplete(engine, repo):
    card = copy.deepcopy(SEND_GCODE_CARD)
    card["errors_raised"] = "ControllerError on error reply"  # forgets TimeoutError
    out = engine.remember([card], repo)
    assert "INCOMPLETE" in out and "TimeoutError" in out
    hit = engine.recall("how does _send_gcode work", repo)
    assert "UNVERIFIED" in hit and "VERIFIED:" not in hit.replace("UNVERIFIED", "")

    # resubmitting a complete card supersedes it
    out = engine.remember([SEND_GCODE_CARD], repo)
    assert "replacing" in out and "INCOMPLETE" not in out
    hit = engine.recall("how does _send_gcode work", repo)
    assert "VERIFIED: code unchanged" in hit and "UNVERIFIED" not in hit


def test_missing_fields_rejected(engine, repo):
    out = engine.remember([{"kind": "function", "symbols": ["greet"], "purpose": "x"}], repo)
    assert "NOT SAVED" in out and "inputs" in out
    out = engine.remember([dict(GREET_CARD, symbols=["no_such_fn"])], repo)
    assert "NOT SAVED" in out and "not found" in out


def test_error_note_exact_match_and_related_expansion(engine, repo):
    engine.remember([SEND_GCODE_CARD], repo)
    engine.remember([{
        "kind": "error", "symbols": ["RobotClass._send_gcode", "move_to_coordinate"],
        "message": "No ack from controller after 3 retries",
        "cause": "Controller asleep after idle, or USB cable unplugged.",
        "fix_hint": "Send M400 to wake it, check the serial port.",
    }], repo)
    hit = engine.recall("my script crashed", repo,
                        error_text="TimeoutError: No ack from controller after 3 retries")
    assert "No ack from controller" in hit and "Controller asleep" in hit
    # the related function card comes along
    assert "function: RobotClass._send_gcode" in hit


def test_bug_lifecycle(engine, repo):
    engine.remember([{
        "kind": "bug", "symbols": ["_send_gcode"], "title": "First move after idle times out",
        "symptom": "first command after 5 minutes idle fails", "root_cause": "controller drops first packet",
        "state": "open"}], repo)
    hit = engine.recall("why does the first move after idle time out", repo)
    assert "bug (open)" in hit
    edit(repo, "robot/robo.py", "for _ in range(MAX_RETRIES):", "for _ in range(MAX_RETRIES + 1):")
    hit = engine.recall("why does the first move after idle time out", repo)
    assert "possibly fixed, re-check" in hit


def test_fact_only_served_with_function_card(engine, repo):
    engine.remember([{"kind": "fact", "symbols": ["RobotClass.__init__"],
                      "statement": "Robot speed limit is read from config/robot.yaml speed.max"}], repo)
    assert engine.recall("where is the robot speed limit configured", repo) == NOTHING
    engine.remember([{**GREET_CARD, "symbols": ["RobotClass.__init__"],
                      "purpose": "Creates the robot: stores the port and loads settings from CONFIG_FILE via load.",
                      "steps": ["store port", "last_cmd = None", "settings = load(CONFIG_FILE)"]}], repo)
    hit = engine.recall("where is the robot speed limit configured", repo)
    assert "speed.max" in hit and "function: RobotClass.__init__" in hit


def test_flag_hides_note(engine, repo):
    out = engine.remember([GREET_CARD], repo)
    nid = out.split()[1]
    assert "Flagged" in engine.flag(nid, "says Hello but it is Hi")
    assert engine.recall("What does greet do?", repo) == NOTHING


def test_secrets_redacted(engine, repo):
    card = dict(GREET_CARD, edge_cases="Used with api_key='sk-abcdefghijklmnopqrstuvwxyz123456' in tests")
    out = engine.remember([card], repo)
    assert "secret" in out
    hit = engine.recall("What does greet do?", repo)
    assert "sk-abcdef" not in hit and "[REDACTED]" in hit


def test_question_learned_from_reuse(engine, repo):
    engine.remember([GREET_CARD], repo, question="What does greet do?")
    engine.recall("What does greet do exactly?", repo)
    store = engine.backend.store
    nid = store.live_notes(engine.context(repo).repo_id)[0]["note_id"]
    n = store.note(nid)
    assert n["reuse_count"] == 1


def test_stats(engine, repo):
    engine.remember([GREET_CARD], repo)
    engine.recall("What does greet do?", repo)
    s = engine.stats_text(repo)
    assert "served_verified" in s and "function" in s


def test_notes_about_the_answering_process_rejected(engine, repo):
    meta = {"kind": "fact", "symbols": ["greet"],
            "statement": "Answered from VERIFIED notes n_40c3e600 and n_19dfebef without rereading code."}
    out = engine.remember([meta], repo)
    assert "NOT SAVED" in out and "how you answered" in out
    real = {"kind": "fact", "symbols": ["greet"], "statement": "greet never prints; the __main__ block prints."}
    assert "Saved" in engine.remember([real], repo)
