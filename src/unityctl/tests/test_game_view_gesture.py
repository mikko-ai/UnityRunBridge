import json
from types import SimpleNamespace

import pytest

from unityctl import cli, game_view_gesture
from unityctl.jobs import JobTimeout

FRAME_TOKEN = "a" * 32


def path_at(project):
    path = project / "gesture.json"
    path.write_text(json.dumps({"referenceWidth": 640, "referenceHeight": 360, "points": [
        {"atMs": 0, "x": 30, "y": 70},
        {"atMs": 400, "x": 300, "y": 70},
    ]}))
    return path


@pytest.mark.parametrize("key,value", [("x", 640), ("x", True), ("y", -1), ("y", float("nan")), ("atMs", 0),
                                      ("atMs", 99), ("atMs", 10001)])
def test_gesture_cli_rejects_invalid_points_before_bridge(tmp_path, key, value):
    path = path_at(tmp_path)
    body = json.loads(path.read_text())
    body["points"][-1][key] = value
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError):
        game_view_gesture.read_trajectory(path)


def test_gesture_cancel_on_timeout_targets_only_accepted_job(tmp_path, monkeypatch):
    requests = []

    class Client:
        def post(self, route, payload):
            requests.append((route, payload))
            return {"ok": True, "jobId": "job-fixture"} if route.endswith("start") else {"ok": True}

    client = Client()
    monkeypatch.setattr(game_view_gesture, "discover", lambda _: SimpleNamespace(base_url="unused", token="unused"))
    monkeypatch.setattr(game_view_gesture, "BridgeClient", lambda *_: client)
    monkeypatch.setattr(game_view_gesture, "require_bridge_route", lambda *args: None)

    def timeout(*args, **kwargs):
        raise JobTimeout("timeout")

    monkeypatch.setattr(game_view_gesture, "wait_for_job", timeout)
    args = SimpleNamespace(gesture_action="run", backend="input-system", trajectory=path_at(tmp_path),
                           no_wait=False, frame_token=FRAME_TOKEN)
    result = game_view_gesture.run(args, tmp_path)
    assert result["code"] == "gesture_wait_unverified" and result["cancelConfirmed"]
    assert [route for route, _ in requests] == ["game-view-gesture/start", "game-view-gesture/cancel"]
    assert requests[0][1]["frameToken"] == FRAME_TOKEN
    assert requests[1][1] == {"jobId": "job-fixture"}


@pytest.mark.parametrize("token", [None, "old-format", "z" * 32])
def test_gesture_without_valid_snapshot_receipt_never_discovers_bridge(tmp_path, monkeypatch, token):
    def unexpected(_):
        pytest.fail("Missing frame token must be rejected before opening the Bridge")

    monkeypatch.setattr(game_view_gesture, "discover", unexpected)
    args = SimpleNamespace(gesture_action="run", backend="input-system", trajectory=path_at(tmp_path),
                           no_wait=False, frame_token=token)
    assert game_view_gesture.run(args, tmp_path)["code"] == "gesture_frame_required"


def test_agent_gesture_uses_fresh_frame_and_needs_separate_scene_assertion(tmp_path, monkeypatch, capsys):
    for name in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / name).mkdir()
    args = ("--project", str(tmp_path), "agent-run")

    def invoke(*argv):
        code = cli.main([*args, *argv])
        out = capsys.readouterr()
        return code, json.loads(out.out or out.err)

    _, run = invoke("start", "--name", "gesture")
    step = ("step", "--session-id", run["sessionId"], "--why", "test path")
    gesture = ("--", "game-view-gesture", "run", "--backend", "input-system", "--trajectory", str(path_at(tmp_path)))
    calls = []
    receipt = {}

    def snapshot(args):
        path = tmp_path / args.target_directory / "gesture-frame.png"
        path.write_bytes(b"synthetic")
        return {"ok": True, "path": str(path), "agentImageAccess": "allow", "width": 320, "height": 180,
                "referenceScreen": {"width": 640, "height": 360}, **receipt}

    def dispatch_pointer(args):
        calls.append(args.frame_token)
        return {"ok": True, "inputDispatched": True, "released": True, "referenceWidth": 640,
                "referenceHeight": 360, "trajectory": args.gesture_payload["points"]}

    monkeypatch.setattr(cli, "cmd_snapshot", snapshot)
    monkeypatch.setattr(cli, "cmd_game_view_gesture", dispatch_pointer)
    assert invoke(*step, *gesture)[0] == 1
    assert invoke(*step, "--", "snapshot")[0] == 0
    assert "没有手势凭据" in invoke(*step, "--frame", "gesture-frame.png", *gesture)[1]["message"]
    receipt["gestureFrameToken"] = FRAME_TOKEN
    assert invoke(*step, "--", "snapshot")[0] == 0
    assert invoke(*step, "--frame", "gesture-frame.png", *gesture, "--frame-token", "b" * 32)[0] == 1
    assert invoke(*step, "--expect", "released=true", "--frame", "gesture-frame.png", *gesture)[0] == 1
    assert invoke(*step, "--frame", "gesture-frame.png", *gesture)[0] == 0
    assert invoke(*step, "--frame", "gesture-frame.png", *gesture)[0] == 1
    assert calls == [FRAME_TOKEN]
    _, end = invoke("finish", "--session-id", run["sessionId"])
    assert end["status"] == "unverified"
