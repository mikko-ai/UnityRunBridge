import json

import pytest

from unityctl.vision_evidence import FILENAME, VisionEvidence, parse_vision_evidence, session_directory
from unityctl.watch import _vision_evidence_for


def test_vision_history_is_bounded_and_only_confirms_acknowledged_dispatches(tmp_path):
    session = tmp_path / ".unity-agent" / "sessions" / "fixture"
    session.mkdir(parents=True)
    evidence = VisionEvidence(tmp_path, session.name)
    evidence.emit("ready")
    for frame in range(1, 66):
        known = {frame: dict(command="update", frameId=frame, epoch=1, x=.4, y=.6, score=.99,
                             token="secret", frameRef="not-for-browser")}
        evidence.report_dispatch({"lastQueuedFrameId": frame - 1}, known)
        evidence.report_dispatch({"lastQueuedFrameId": frame}, known)
        evidence.report_dispatch({"lastQueuedFrameId": frame}, known)
    evidence.emit("finished", reason="duration_elapsed", deviceRemoved=True, releaseQueued=True)
    raw = (session / FILENAME).read_bytes()
    assert b"secret" not in raw and b"frameRef" not in raw
    rows = parse_vision_evidence(raw, session.name)
    assert len(rows) == 24 and rows[-2]["frameId"] == 65
    assert rows[-1]["deviceRemoved"] and rows[-1]["releaseQueued"]
    assert rows[-1]["playerResult"] == "unverified"
    assert _vision_evidence_for(tmp_path, "another") is None
    assert _vision_evidence_for(tmp_path, session.name) == rows
    assert parse_vision_evidence(raw, "wrong-scope") is None


def test_vision_evidence_refuses_symlink_and_malformed_shapes(tmp_path):
    sessions = tmp_path / ".unity-agent" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "alias").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="已存在"):
        session_directory(tmp_path, "alias")
    value = {"version": 1, "sessionId": "a", "events": [{"type": [], "at": "now"}]}
    assert parse_vision_evidence(json.dumps(value).encode(), "a") is None
