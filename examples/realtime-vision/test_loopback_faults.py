"""Fault injection through HTTP: real OpenCV worker and Watch, no Unity or foreground."""

import contextlib
import http.server
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import pytest

import test_worker
from unityctl.client import BridgeClient
from unityctl.realtime_vision import VisionStream
from unityctl.realtime_vision_worker import run_continuous
from unityctl.watch import create_watch_server


@contextlib.contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("fault", ["late_frame_and_slow_watch", "device_takeover", "disconnect"])
def test_continuous_worker_and_readonly_watch_over_http(fault):
    fixture = test_worker.WorkerVisionTest()
    fixture.setUp()
    try:
        exercise(fault, fixture)
    finally:
        fixture.doCleanups()


def exercise(fault, fixture):
    late = fault == "late_frame_and_slow_watch"
    blank = fixture.image.tobytes()
    fixture.at(28, 60)
    target = fixture.image.tobytes()
    lease, token, control = "ab" * 16, "private-bridge-token", "bd" * 16
    def grant(number):
        return f"{number:032x}"
    began, observing, advanced = (threading.Event() for _ in range(3))
    sent, empty, watch_result = [], [], []
    preview_queries = []
    scope = "de" * 16

    class Host(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, status=200, *, frame=None, preview=False):
            binary = frame is not None
            data = body if binary else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
            if binary:
                headers = {"Format": "rgba8-top-left-v1", "Frame": frame, "Epoch": 1,
                           "Captured-Tick": frame * 100, "Clock-Hz": 10000000, "Width": 96, "Height": 128,
                           "Reference-Width": 192, "Reference-Height": 256}
                headers.update({"View-Scope": scope, "Age-Ms": 90} if preview else {"Frame-Ref": grant(frame)})
                for key, value in headers.items():
                    self.send_header("X-Vision-" + key, str(value))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("X-Bridge-Token") != token:
                return self.reply({"code": "unauthorized"}, 401)
            route = urlsplit(self.path)
            if route.path == "/vision/v1/preview":
                preview_queries.append((parse_qs(route.query), self.headers.get("X-Vision-Stream")))
                observing.set()
                if late and not advanced.wait(.5):
                    return self.reply({"code": "preview_blocked_control"}, 500)
                return self.reply(target, frame=2, preview=True)
            if route.path != "/vision/v1/latest" or self.headers.get("X-Vision-Stream") != lease:
                return self.reply({"code": "not_found"}, 404)
            query = parse_qs(route.query)
            if query.get("intent") != ["control"]:
                return self.reply({"code": "wrong_feed"}, 400)
            after = int(query["after"][0])
            if after == 0:
                return self.reply(target, frame=1)
            if not late and not observing.wait(.5):
                return self.reply({"code": "preview_not_started"}, 500)
            if fault == "disconnect":
                self.close_connection = True
                return  # Close the socket without an HTTP response.
            if late and after == 1 and len(empty) < 2:
                reason = ("no_new_frame", "control_frame_too_old")[len(empty)]
                empty.append(reason)
                body = {"ok": True, "code": "vision_no_new_frame"}
                if reason != "no_new_frame":
                    body["reason"] = reason
                return self.reply(body)
            if late and after == 1 and not observing.wait(.5):
                return self.reply({"code": "preview_not_started"}, 500)
            return self.reply(blank if after == 3 else target, frame=after + 1)

        def do_POST(self):
            if self.headers.get("X-Bridge-Token") != token:
                return self.reply({"code": "unauthorized"}, 401)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/vision/v1/start":
                return self.reply({"ok": True, "streamId": lease, "sessionId": "fault"})
            if self.path == "/vision/v1/stop":
                return self.reply({"ok": True})
            if self.path != "/vision/v1/control" or body.get("streamId") != lease:
                return self.reply({"code": "not_found"}, 404)
            command, ref = body["command"], body.get("frameRef")
            sent.append((command, ref))
            if command == "begin":
                began.set()
            if command == "update" and ref == grant(2):
                return self.reply({"code": "vision_frame_stale" if late else "vision_control_closed"}, 409)
            if command == "update" and ref == grant(3):
                advanced.set()
            ended = command in {"release", "status"}
            return self.reply({"ok": True, "controlId": control, "state": "ended" if ended else "active",
                               "reason": ({"device_takeover": "pointer_device_changed",
                                           "disconnect": "vision_control_observation_timeout"}.get(fault)
                                          if ended else None),
                               "deviceRemoved": ended, "releaseQueued": command == "release"})

    bridge = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
    info = SimpleNamespace(pid=1, base_url=f"http://127.0.0.1:{bridge.server_port}", token=token)
    with (
        serving(bridge),
        patch("unityctl.watch.read_bridge_info", return_value=info),
        patch("unityctl.watch.is_pid_alive", return_value=True),
    ):
        watch, url = create_watch_server(fixture.root, session_id="fault", realtime=True)
        with serving(watch):
            stream = VisionStream(BridgeClient(info.base_url, token))
            stream.start("fault")
            poll_reasons = []
            remember_empty = stream._remember_empty

            def remember(reason):
                poll_reasons.append(reason)
                remember_empty(reason)

            stream._remember_empty = remember

            def read_watch():
                try:
                    assert began.wait(1)
                    with urlopen(url + "live-frame", timeout=2) as response:
                        watch_result.append((json.loads(response.headers["X-Watch-Frame"]), response.read()))
                except Exception as exc:
                    watch_result.append(exc)

            reader = threading.Thread(target=read_watch, daemon=True)
            reader.start()
            try:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    assert run_continuous(stream, fixture.detector, 1, 1000) == 1
                reader.join(timeout=3)
            finally:
                stream.close()

    assert preview_queries == [({"sessionId": ["fault"], "after": ["0"]}, None)]
    assert len(watch_result) == 1 and not isinstance(watch_result[0], Exception), watch_result
    meta, data = watch_result[0]
    assert meta["id"] == 2 and data == target
    assert scope not in str(meta) and token not in str(meta)
    events = [json.loads(line) for line in output.getvalue().splitlines()]
    if late:
        assert poll_reasons == ["no_new_frame", "control_frame_too_old"]
        assert sent == [("begin", grant(1)), ("update", grant(2)), ("update", grant(3)), ("release", None)]
        assert any(row.get("event") == "control_rejected" and row["frameId"] == 2 for row in events)
        assert events[-1]["reason"] == "vision_target_lost"
    else:
        expected = [("begin", grant(1))]
        if fault == "device_takeover":
            expected += [("update", grant(2))]
        assert sent == [*expected, ("status", None)]
        assert events[-1]["reason"] == ("pointer_device_changed" if fault == "device_takeover" else
                                       "vision_control_observation_timeout")
        assert events[-1]["control"]["deviceRemoved"] is True
