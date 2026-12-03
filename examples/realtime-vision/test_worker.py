"""Detector checks in the isolated OpenCV environment, without a Unity connection."""

import contextlib
import http.server
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import numpy as np

from unityctl.realtime_vision import LiveFrame
from unityctl.client import BridgeClientError
from unityctl.realtime_vision_worker import TemplateDetector, run, run_continuous


class WorkerVisionTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        pattern = np.random.default_rng(361).integers(0, 256, (12, 16, 3), dtype=np.uint8)
        texture = Path(root.name) / "template.ppm"
        self.root = Path(root.name)
        self.template = texture
        texture.write_bytes(b"P6\n16 12\n255\n" + pattern.tobytes())
        self.detector = TemplateDetector(texture, [.08, .12, .92, .96], .94, .10)
        self.pattern = pattern
        self.image = np.full((128, 96, 4), 255, dtype=np.uint8)
        self.image[:, :, :3] = 16

    def at(self, x, y):
        self.image[y:y + 12, x:x + 16, :3] = self.pattern

    def sample(self):
        return LiveFrame(9, 1, 30, 10000000, 96, 128, 192, 256, self.image.tobytes(), "fc" * 16)

    def test_position_is_normalized_in_source_frame(self):
        self.at(50, 71)
        found = self.detector.detect(self.sample())
        self.assertEqual(found.frame_id, 9)
        self.assertAlmostEqual(found.x, 58 / 96)
        self.assertAlmostEqual(found.y, 77 / 128)

    def test_absent_outside_roi_and_duplicate_targets_are_not_actions(self):
        self.assertIsNone(self.detector.detect(self.sample()))
        self.at(0, 0)
        self.assertIsNone(self.detector.detect(self.sample()))
        self.at(20, 25)
        self.at(55, 75)
        self.assertIsNone(self.detector.detect(self.sample()))

    def run_over_loopback(self, *, present):
        token = "unit-bridge-token"
        lease = "ab" * 16
        grant = "fc" * 16
        sent = []
        blank = self.image.tobytes()
        if present:
            self.at(28, 60)
        observed = self.image.tobytes()

        class Host(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, payload, status=200, frame=None):
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Content-Type", "application/octet-stream" if frame else "application/json")
                if frame:
                    for key, value in {"Format": "rgba8-top-left-v1", "Frame": frame, "Frame-Ref": grant,
                                       "Epoch": 1, "Captured-Tick": 123, "Clock-Hz": 10000000,
                                       "Width": 96, "Height": 128,
                                       "Reference-Width": 192, "Reference-Height": 256}.items():
                        self.send_header("X-Vision-" + key, str(value))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get("X-Bridge-Token") != token:
                    return self.reply({"code": "unauthorized"}, 401)
                route = urlsplit(self.path)
                if route.path == "/capabilities":
                    return self.reply({"capabilities": ["realtime-vision-v1"]})
                if route.path == "/game-view-gesture/status":
                    return self.reply({"ready": True, "backends": ["input-system"]})
                if route.path == "/vision/v1/latest" and self.headers.get("X-Vision-Stream") == lease:
                    after = parse_qs(route.query).get("after", ["0"])[0]
                    if after == "0":
                        return self.reply(blank, frame=1)
                    if after == "1":
                        return self.reply(observed, frame=2)
                    return self.reply({"ok": True, "code": "vision_no_new_frame"})
                if route.path == "/jobs/test":
                    return self.reply({"job": {"status": "succeeded", "result": {"released": True}}})
                return self.reply({"code": "not_found"}, 404)

            def do_POST(self):
                if self.headers.get("X-Bridge-Token") != token:
                    return self.reply({"code": "unauthorized"}, 401)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/vision/v1/start":
                    sent.append(("start", body))
                    return self.reply({"ok": True, "sessionId": "fixture", "streamId": lease})
                if body.get("streamId") == lease and self.path == "/vision/v1/gesture":
                    sent.append(("gesture", body))
                    return self.reply({"ok": True, "jobId": "test"})
                if body.get("streamId") == lease and self.path == "/vision/v1/stop":
                    sent.append(("stop", body))
                    return self.reply({"ok": True})
                return self.reply({"code": "vision_stream_closed"}, 400)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
        server.daemon_threads = True
        owner = threading.Thread(target=server.serve_forever, daemon=True)
        owner.start()
        profile = self.root / "profile.json"
        profile.write_text(json.dumps({
            "roi": [.08, .12, .92, .96], "threshold": .94, "ambiguityMargin": .10,
            "start": [.1, .2], "end": [.7, .7], "durationMs": 250,
        }))
        local_info = SimpleNamespace(base_url=f"http://127.0.0.1:{server.server_port}", token=token)
        args = SimpleNamespace(profile=profile, template=self.template, project=self.root,
                               session_id="fixture", timeout=.5, continuous=False)
        stdout = io.StringIO()
        try:
            with patch("unityctl.realtime_vision_worker.discover", return_value=local_info), contextlib.redirect_stdout(stdout):
                code = run(args)
        finally:
            server.shutdown()
            server.server_close()
            owner.join(timeout=2)
        return code, sent, [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_worker_waits_for_new_frame_and_submits_exactly_its_reference(self):
        code, sent, events = self.run_over_loopback(present=True)
        self.assertEqual(code, 0)
        self.assertEqual([op for op, _ in sent], ["start", "gesture", "stop"])
        self.assertEqual(events[0]["frameId"], 1)
        self.assertEqual(events[1]["frameId"], 2)
        self.assertEqual(sent[1][1]["frameRef"], "fc" * 16)
        self.assertEqual(sent[1][1]["referenceWidth"], 192)

    def test_missing_cue_times_out_without_submitting_an_input(self):
        code, sent, events = self.run_over_loopback(present=False)
        self.assertEqual(code, 1)
        self.assertEqual([op for op, _ in sent], ["start", "stop"])
        self.assertEqual(events[-1]["code"], "vision_target_timeout")

    def test_continuous_uses_latest_visual_position_and_releases_on_loss_without_rearming(self):
        blank = self.sample()
        self.at(22, 72)
        left = self.sample()
        self.image[:, :, :3] = 16
        self.at(58, 72)
        right = self.sample()
        sent = []
        frames = iter([LiveFrame(index, 1, index, frame.clock_hz, frame.width, frame.height,
                                 frame.reference_width, frame.reference_height, frame.rgba, str(index))
                       for index, frame in enumerate([blank, left, right, left, blank, right], 1)])

        def control(command, *, control_id=None, frame=None, point=None, score=None):
            sent.append((command, frame.id if frame else None, point, control_id))
            return {"controlId": "test", "state": "ended" if command == "release" else "active",
                    "reason": None, "releaseQueued": command == "release", "deviceRemoved": command == "release"}

        stream = SimpleNamespace(latest=lambda **_: next(frames), control=control)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(run_continuous(stream, self.detector, .5, 250), 1)
        self.assertEqual([s[:2] for s in sent], [("begin", 2), ("update", 3), ("update", 4), ("release", None)])
        self.assertLess(sent[0][2][0], sent[1][2][0])
        self.assertEqual(sent[0][2], sent[2][2])
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1])["reason"], "vision_target_lost")

    def test_continuous_disconnect_sends_only_cancel_not_a_retry(self):
        self.at(22, 72)
        sent = []
        def latest(*, after, for_control):
            self.assertTrue(for_control)
            if after:
                raise BridgeClientError("lost", "vision_transport_error")
            return self.sample()
        def control(command, **kwargs):
            sent.append(command)
            return {"controlId": "test", "state": "active"}
        stream = SimpleNamespace(latest=latest, control=control)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(BridgeClientError):
            run_continuous(stream, self.detector, .5, 250)
        self.assertEqual(sent, ["begin", "status", "cancel"])


if __name__ == "__main__":
    unittest.main()
