import json
from pathlib import Path

from unityctl import cli
from unityctl import agent_console
from unityctl.agent_run import _check, _expectation
from unityctl.run_events import summarize_agent_timing
from unityctl.watch import _run_status, read_events


def test_agent_trace_links_live_intent_command_click_and_verified_result(tmp_path, capsys, monkeypatch):
    for name in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / name).mkdir()

    def invoke(*args):
        code = cli.main(["--project", str(tmp_path), "agent-run", *args])
        out = capsys.readouterr()
        return code, json.loads(out.out or out.err)

    code, opening = invoke("start", "--name", "preview")
    assert code == 0
    ident = opening["sessionId"]
    session = Path(opening["sessionPath"])
    assert _run_status(read_events(session)) == "running"
    base = ("step", "--session-id", ident, "--why", "核对弹窗行为")

    def snapshot(args):
        frame = Path(args.target_directory) / "screenshot-1.png"
        frame.write_bytes(b"png")
        assert read_events(session)[-1]["type"] == "step-started"
        return {"ok": True, "path": str(frame), "agentImageAccess": "allow", "width": 640, "height": 360,
                "referenceScreen": {"width": 1280, "height": 720}}

    monkeypatch.setattr(cli, "cmd_snapshot", snapshot)
    monkeypatch.setattr(cli, "cmd_click_at", lambda _: {"ok": True, "clicked": "ReviewCanvas/Open"})
    monkeypatch.setattr(cli, "cmd_gameplay", lambda _: {"ok": True, "result": "confirm"})

    assert invoke(*base, "--", "snapshot")[0] == 0
    args = ("--frame", "screenshot-1.png", "--", "click-at", "--x", "160", "--y", "90",
            "--image-width", "640", "--image-height", "360", "--reference-width", "1280", "--reference-height", "720")
    assert invoke(*base, *args)[0] == 0
    assert invoke(*base, *args)[0] == 1  # A click invalidates the old frame; never automatically replay it.
    assert invoke(*base, "--expect", 'result="confirm"', "--", "gameplay", "invoke", "Demo.Focus")[0] == 0
    assert invoke("finish", "--session-id", ident)[1]["status"] == "passed"
    assert cli.main(["--project", str(tmp_path), "runs", "list", "--kind", "agent"]) == 0
    assert json.loads(capsys.readouterr().out)["runs"][0]["key"] == f"agent:{ident}"
    assert cli.main(["--project", str(tmp_path), "runs", "show", f"agent:{ident}"]) == 0
    indexed = json.loads(capsys.readouterr().out)["record"]
    assert indexed["status"] == "passed"
    assert indexed["steps"][1]["marker"] == {"x": .25, "y": .25}
    assert indexed["steps"][1]["screenshot"] == str(session / "artifacts/screenshot-1.png")
    assert indexed["steps"][2]["verification"]["actual"] == "confirm"
    rows = read_events(session)
    assert rows[1]["why"] == "核对弹窗行为" and rows[1]["command"].startswith("unityctl snapshot")
    assert rows[4]["marker"] == {"x": .25, "y": .25}
    assert rows[4]["clicked"] == "ReviewCanvas/Open"
    assert rows[-2]["verification"] == {"field": "result", "actual": "confirm", "expected": "confirm",
                                          "found": True, "passed": True}


def test_agent_assertions_have_to_pass_and_private_frames_are_not_indexed(tmp_path, capsys, monkeypatch):
    for name in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / name).mkdir()

    def invoke(*args):
        code = cli.main(["--project", str(tmp_path), "agent-run", *args])
        out = capsys.readouterr()
        return code, json.loads(out.out or out.err)

    _, opening = invoke("start", "--name", "negative")
    ident = opening["sessionId"]
    base = ("step", "--session-id", ident, "--why", "检查拒绝路径")
    monkeypatch.setattr(cli, "cmd_snapshot", lambda _: {"ok": True, "agentImageAccess": "deny", "path": "/private.png"})
    _, denied = invoke(*base, "--", "snapshot")
    assert denied["code"] == "agent_image_denied" and "path" not in denied
    monkeypatch.setattr(cli, "cmd_gameplay", lambda _: {"ok": True, "result": "launcher"})
    code, result = invoke(*base, "--expect", 'result="confirm"', "--", "gameplay", "invoke", "Demo.Focus")
    assert code == 1 and result["verification"]["actual"] == "launcher"
    assert invoke("finish", "--session-id", ident)[1]["status"] == "failed"


def test_agent_result_path_can_read_arrays_and_keeps_numeric_object_keys():
    response = {"node": {"text": "ready"}, "nodes": [{"active": True}], "byId": {"0": "zero"}}
    for expect in ('node.text="ready"', "nodes.0.active=true", 'byId.0="zero"'):
        assert _check(response, _expectation(expect))["passed"]
    for expect, reason in (
        ('text="ready"', "missing_field"),
        ("nodes.name.active=true", "invalid_array_index"),
        ("nodes.1.active=true", "array_index_out_of_range"),
        ("node.text.value=true", "not_container"),
    ):
        result = _check(response, _expectation(expect))
        assert not result["found"] and result["reason"] == reason
    assert _check(response, _expectation('node.text="wrong"'))["reason"] == "value_mismatch"


def test_agent_does_not_treat_partial_hierarchy_count_as_exact(tmp_path, capsys, monkeypatch):
    for name in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / name).mkdir()
    def invoke(*args):
        code = cli.main(["--project", str(tmp_path), "agent-run", *args])
        out = capsys.readouterr()
        return code, json.loads(out.out or out.err)

    _, opening = invoke("start", "--name", "case")
    session = Path(opening["sessionPath"])
    monkeypatch.setattr(cli, "cmd_hierarchy", lambda _: {"ok": True, "matchedCount": 0, "partial": True})
    exit_code, result = invoke("step", "--session-id", opening["sessionId"], "--why", "检查范围",
                               "--expect", "matchedCount=0", "--", "hierarchy", "find", "--name", "absent", "--count")
    assert exit_code == 1 and result["code"] == "agent_expectation_unverified"
    assert result["verification"]["reason"] == "partial_result"
    assert result["durationMs"] >= 0
    step = read_events(session)[-1]
    assert step["durationMs"] == result["durationMs"] and step["timingClass"] == "lookup"


def test_agent_input_uses_environment_and_never_records_the_value_or_echoed_error(tmp_path, capsys, monkeypatch):
    for name in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / name).mkdir()
    secret = "local-only-fixture-value"
    monkeypatch.setenv("DEMO_INPUT", secret)

    def invoke(*args):
        code = cli.main(["--project", str(tmp_path), "agent-run", *args])
        output = capsys.readouterr()
        assert secret not in output.out + output.err
        return code, json.loads(output.out or output.err)

    _, opened = invoke("start", "--name", "input")
    session = Path(opened["sessionPath"])
    base = ("step", "--session-id", opened["sessionId"], "--why", f"填入{secret}", "--", "input", "Canvas/Field")
    assert invoke(*base, "--text", secret)[0] == 1
    assert len(read_events(session)) == 1
    calls = []
    def input_stub(args):
        calls.append(args.text_env)
        return {"ok": bool(len(calls) % 2), "code": secret, "message": secret, "body": {"input": secret}}

    monkeypatch.setattr(cli, "cmd_input", input_stub)
    assert invoke(*base, "--text-env", "DEMO_INPUT")[0] == 0
    assert invoke(*base, "--text-env", "DEMO_INPUT")[1]["code"] == "agent_input_failed"
    assert calls == ["DEMO_INPUT", "DEMO_INPUT"]
    assert secret not in (session / "run-events.jsonl").read_text()


def test_console_capture_never_replaces_or_closes_a_different_session(tmp_path, monkeypatch):
    calls = []
    class Client:
        version = "0.4.1"

        def get_status(self):
            return {"bridgeVersion": self.version}

        def post(self, route, payload):
            calls.append((route, payload))
            return {"ok": False, "code": "session_busy" if route.endswith("start") else "session_changed"}

    client = Client()
    monkeypatch.setattr(agent_console, "_console_client", lambda project: client)
    session = tmp_path / "run"
    assert agent_console.start_capture(tmp_path, session)["reason"] == "ownership_guard_unverified"
    assert calls == []
    client.version = "0.7.1"
    assert agent_console.start_capture(tmp_path, session)["reason"] == "another_session_active"
    assert calls[0][1]["requireIdleSession"] is True
    assert agent_console.finish_capture(tmp_path, session)["state"] == "unavailable"
    assert calls[1] == ("session/end", {"requiredSessionId": "run"})
    assert agent_console.console_status(session)["available"] is False


def test_timing_counts_measured_steps_unattributed_gaps_and_no_model_placeholder():
    def event(kind, second, **details):
        return {"type": kind, "at": f"2026-11-30T00:00:{second:02d}Z", **details}
    metrics = summarize_agent_timing([
        event("step-started", 1), event("step-finished", 4, durationMs=250, timingClass="capture"),
        event("step-started", 13), event("step-finished", 16, durationMs=12, timingClass="lookup", assertionMs=2),
        event("step-started", 15), event("step-finished", 17, durationMs=float("nan"), timingClass="capture"),
    ])
    assert metrics == {"measuredMsByClass": {"capture": 250, "lookup": 12, "assertion": 2},
                       "unattributedGapMs": 9000, "unattributedGapCount": 1}
