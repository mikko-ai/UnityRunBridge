import io
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from unityctl.client import BridgeClientError


smoke = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts" / "run-unity-smoke.py"))
maintain = smoke["maintain_fixture_hold_until_reload"]


def test_reload_hold_does_not_send_a_frame_returned_after_callback(tmp_path):
    before = tmp_path / "before.txt"
    calls = []

    class Stream:
        def latest(self, *, after, for_control):
            assert for_control
            if after == 11:
                before.touch()
            return SimpleNamespace(id=after + 1)

        def control(self, command, *, control_id, frame, point):
            calls.append((command, control_id, frame.id, point))
            return {"state": "active"}

    assert maintain(Stream(), "lease", 10, (.5, .5), before) == {"updates": 1, "stoppedBy": "reload_callback"}
    assert calls == [("update", "lease", 11, (.5, .5))]


def test_reload_hold_rejects_stale_frame_and_does_not_retry_lost_foreground(tmp_path):
    reads, offered = [], []

    class Stream:
        def latest(self, *, after, for_control):
            assert for_control
            reads.append(after)
            return SimpleNamespace(id=after + 1)

        def control(self, command, *, control_id, frame, point):
            offered.append(frame.id)
            if len(offered) == 1:
                raise BridgeClientError("stale", "vision_frame_stale")
            raise BridgeClientError("background", "game_view_application_background")

    assert maintain(Stream(), "lease", 10, (.5, .5), tmp_path / "before.txt") == {
        "updates": 0, "stoppedBy": "game_view_application_background",
    }
    assert reads == [10, 11] and offered == [11, 12]


def test_reload_hold_has_a_hard_test_window_even_when_no_frame_arrives(monkeypatch, tmp_path):
    times = iter((0, 0, .05, .11))
    real_time = SimpleNamespace(monotonic=lambda: next(times), sleep=lambda _: None)
    monkeypatch.setitem(maintain.__globals__, "time", real_time)
    requests = []

    def no_frame(**kwargs):
        requests.append(kwargs)
        return None

    stream = SimpleNamespace(latest=no_frame)
    assert maintain(stream, "lease", 4, (.5, .5), tmp_path / "before.txt", seconds=.1) == {
        "updates": 0, "stoppedBy": "window_elapsed",
    }
    assert requests == [{"after": 4, "for_control": True}] * 2


def test_reload_hold_never_offers_frames_that_arrive_after_the_test_window(monkeypatch, tmp_path):
    times = iter((0, 0, .2))
    fake_time = SimpleNamespace(monotonic=lambda: next(times))
    monkeypatch.setitem(maintain.__globals__, "time", fake_time)
    stream = SimpleNamespace(latest=lambda **_: SimpleNamespace(id=5))
    assert maintain(stream, "lease", 4, (.5, .5), tmp_path / "before.txt", seconds=.1) == {
        "updates": 0, "stoppedBy": "window_elapsed",
    }


@pytest.mark.parametrize("stale_pixels", (False, True))
def test_watch_smoke_preserves_first_error_and_checks_stale_preview(monkeypatch, tmp_path, stale_pixels):
    import unityctl.watch

    collect = smoke["collect_live_watch"]
    namespace = collect.__wrapped__.__globals__
    noop = lambda *args, **kwargs: None
    server = SimpleNamespace(serve_forever=noop, shutdown=noop, server_close=noop)
    monkeypatch.setattr(unityctl.watch, "create_watch_server", lambda *a, **kw: (server, "loopback/"))
    monkeypatch.setitem(namespace, "threading", SimpleNamespace(
        Event=namespace["threading"].Event,
        Thread=lambda *a, **kw: SimpleNamespace(start=noop, join=noop),
    ))
    monkeypatch.setitem(namespace, "time", SimpleNamespace(sleep=noop))

    def open_preview(url, *, timeout):
        assert url == "loopback/live-frame?after=0"
        reply = io.BytesIO(b'{"code":"vision_preview_unavailable"}')
        reply.headers = {"X-Watch-Frame": "{}"} if stale_pixels else {}
        return reply

    monkeypatch.setitem(namespace, "urlopen", open_preview)
    with pytest.raises(RuntimeError, match="pointer_device_changed"):
        with collect(tmp_path, "test", True):
            raise RuntimeError("pointer_device_changed")
    report = json.loads((tmp_path / "vision-watch-report.json").read_text())
    assert report["resetCursorAfterStop"] == (
        "stale_frame_returned" if stale_pixels else "vision_preview_unavailable")
    assert bool(report["errors"]) is stale_pixels
