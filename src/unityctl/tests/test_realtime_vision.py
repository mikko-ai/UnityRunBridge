import io
from email.message import Message

import pytest

from unityctl.client import BridgeClient, BridgeClientError
from unityctl.realtime_vision import VisionStream, read_frame, read_preview


class Reply(io.BytesIO):
    def __init__(self, payload: bytes, headers: dict, status=200):
        super().__init__(payload)
        self.status = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = str(value)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


def valid_headers():
    return {
        "Content-Type": "application/octet-stream",
        "Content-Length": 24,
        "X-Vision-Format": "rgba8-top-left-v1",
        "X-Vision-Frame": 132,
        "X-Vision-Frame-Ref": "ab" * 16,
        "X-Vision-Epoch": 10,
        "X-Vision-Captured-Tick": 49218,
        "X-Vision-Clock-Hz": 10000000,
        "X-Vision-Width": 2,
        "X-Vision-Height": 3,
        "X-Vision-Reference-Width": 4,
        "X-Vision-Reference-Height": 6,
    }


def test_binary_frame_is_validated_before_exposure():
    rgba = bytes(range(24))
    frame = read_frame(Reply(rgba, valid_headers()), after=131)
    assert (frame.id, frame.epoch, frame.captured_tick, frame.width, frame.height) == (132, 10, 49218, 2, 3)
    assert frame.rgba == rgba
    assert frame.published_tick is None and frame.served_tick is None


def test_binary_timing_is_optional_and_ordered_on_bridge_clock():
    headers = {**valid_headers(), "X-Vision-Published-Tick": 49230, "X-Vision-Served-Tick": 49247}
    frame = read_frame(Reply(bytes(24), headers))
    assert (frame.captured_tick, frame.published_tick, frame.served_tick) == (49218, 49230, 49247)
    for name, invalid in (("X-Vision-Published-Tick", 49217), ("X-Vision-Served-Tick", 49229)):
        with pytest.raises(BridgeClientError):
            read_frame(Reply(bytes(24), {**headers, name: invalid}))


@pytest.mark.parametrize(("name", "bad"), [
    ("Content-Length", "2500000"),
    ("X-Vision-Format", "wrong"),
    ("X-Vision-Frame", 131),
    ("X-Vision-Epoch", 0),
    ("X-Vision-Frame-Ref", "bad"),
    ("X-Vision-Reference-Width", 1),
    ("X-Vision-Width", 641),
    ("X-Vision-Captured-Tick", "-1"),
])
def test_malformed_frame_does_not_consume_payload(name, bad):
    reply = Reply(bytes(24), {**valid_headers(), name: bad})
    with pytest.raises(BridgeClientError):
        read_frame(reply, after=131)
    assert reply.tell() == 0


def test_incomplete_frame_is_rejected():
    with pytest.raises(BridgeClientError, match="不完整"):
        read_frame(Reply(bytes(5), valid_headers()))


@pytest.mark.parametrize(("code", "status"), [
    ("vision_no_new_frame", 200),
    ("vision_backpressure", 429),
])
def test_transient_reply_does_not_create_a_frame(code, status):
    assert read_frame(Reply(
        ('{"ok":%s,"code":"%s"}' % ("true" if status == 200 else "false", code)).encode(),
        {"Content-Type": "application/json"}, status=status,
    )) is None


@pytest.mark.parametrize("url", ["http://localhost:9999", "https://127.0.0.1:9999",
                                 "http://127.0.0.1:9999/path", "http://127.0.0.1:9999?any=1"])
def test_stream_rejects_unexpected_bridge_origins(url):
    with pytest.raises(BridgeClientError, match="本机"):
        VisionStream(BridgeClient(url, "test-token"))


def test_control_frame_reference_is_only_sent_for_begin_and_update(monkeypatch):
    stream = VisionStream(BridgeClient("http://127.0.0.1:9898", "test-token"))
    stream.lease = "af" * 16
    frame = read_frame(Reply(bytes(24), valid_headers()))
    commands = []

    def post(action, payload):
        commands.append((action, payload))
        return {"controlId": "bc" * 16, "state": "active"}

    monkeypatch.setattr(stream, "post", post)
    result = stream.control("begin", frame=frame, point=(.5, .6))
    stream.control("update", control_id=result["controlId"], frame=frame, point=(.5, .7))
    stream.control("release", control_id=result["controlId"])
    assert all(action == "control" for action, _ in commands)
    begin, update, release = [body for _, body in commands]
    assert (begin["frameRef"], begin["backend"]) == (frame.frame_ref, "input-system")
    assert update["controlId"] == result["controlId"] and update["frameRef"] == frame.frame_ref
    assert release == {"command": "release", "streamId": stream.lease, "controlId": result["controlId"]}


def test_control_rejects_inconsistent_reply_or_unbound_update(monkeypatch):
    stream = VisionStream(BridgeClient("http://127.0.0.1:9898", "test-token"))
    stream.lease = "af" * 16
    monkeypatch.setattr(stream, "post", lambda *_: {"controlId": "ba" * 16, "state": "active"})
    with pytest.raises(BridgeClientError, match="不匹配"):
        stream.control("cancel", control_id="ee" * 16)
    with pytest.raises(BridgeClientError, match="当前观察帧"):
        stream.control("update", control_id="ee" * 16)


def _preview_headers():
    headers = valid_headers()
    del headers["X-Vision-Frame-Ref"]
    return {**headers, "X-Vision-View-Scope": "aa" * 16, "X-Vision-Age-Ms": 42,
            "X-Vision-Control-State": "active", "X-Vision-Action": "update", "X-Vision-Action-Frame": 131,
            "X-Vision-Action-Epoch": 10, "X-Vision-Action-X": ".4", "X-Vision-Action-Y": ".5", "X-Vision-Score": ".98"}


def test_preview_packets_never_forward_credentials_and_map_only_queued_actions():
    scope, data, rgba = read_preview(Reply(bytes(24), _preview_headers()), 131, None)
    assert scope == "aa" * 16
    assert data == {"id": 132, "epoch": 10, "width": 2, "height": 3, "capturedTick": 49218, "ageMs": 42,
                    "controlState": "active", "action": {"command": "update", "frameId": 131, "epoch": 10,
                    "x": .4, "y": .5, "delivery": "queued", "score": .98, "rule": "roi-template"}}
    assert bytes(24) == rgba


@pytest.mark.parametrize("changes,scope", [
    ({"X-Vision-Frame-Ref": "ab" * 16}, None),
    ({"X-Vision-Action-Epoch": 9}, None),
    ({}, "bb" * 16),
])
def test_preview_rejects_grants_foreign_epochs_and_session_reincarnation(changes, scope):
    with pytest.raises(BridgeClientError):
        read_preview(Reply(bytes(24), {**_preview_headers(), **changes}), 131, scope)
