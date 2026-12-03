"""Optional local OpenCV worker for image-triggered or continuously tracked Game View gestures."""

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from unityctl.client import BridgeClient, BridgeClientError, require_bridge_route
from unityctl.discovery import discover
from unityctl.jobs import wait_for_job
from unityctl.realtime_vision import LiveFrame, VisionStream
from unityctl.vision_evidence import VisionEvidence


@dataclass(frozen=True)
class Detection:
    frame_id: int
    x: float
    y: float
    score: float


class TemplateDetector:
    def __init__(self, image: Path, roi: list[float], threshold: float, ambiguity_margin: float):
        import cv2
        import numpy as np

        self.cv2 = cv2
        self.np = np
        cv2.setNumThreads(1)
        if image.stat().st_size > 512 * 1024:
            raise ValueError("模板压缩文件大小不得超过 512 KiB")
        raw = cv2.imread(str(image), cv2.IMREAD_COLOR)
        if (raw is None or not 4 <= raw.shape[0] <= 128 or not 4 <= raw.shape[1] <= 128
                or float(np.max(np.std(raw, axis=(0, 1)))) < 1):
            raise ValueError("模板须为 4–128 像素且包含空间差异的 RGB 图像")
        self.template = cv2.cvtColor(raw, cv2.COLOR_BGR2RGB)
        self.roi = roi
        self.threshold = threshold
        self.ambiguity_margin = ambiguity_margin

    def detect(self, frame: LiveFrame) -> Detection | None:
        a, b, c, d = self.roi
        x0, x1 = int(frame.width * a), math.ceil(frame.width * c)
        y0, y1 = int(frame.height * b), math.ceil(frame.height * d)
        height, width, _ = self.template.shape
        if x1 - x0 < width or y1 - y0 < height:
            return None
        source = self.np.frombuffer(frame.rgba, dtype=self.np.uint8).reshape(frame.height, frame.width, 4)
        crop = self.cv2.cvtColor(source[y0:y1, x0:x1], self.cv2.COLOR_RGBA2RGB)
        scores = self.cv2.matchTemplate(crop, self.template, self.cv2.TM_CCOEFF_NORMED)
        _, peak, _, (x, y) = self.cv2.minMaxLoc(scores)
        if not math.isfinite(peak) or peak < self.threshold:
            return None
        # Adjacent peaks belong to the same target; peaks outside this radius compete.
        dx, dy = max(1, width // 2), max(1, height // 2)
        scores[max(0, y - dy):y + dy + 1, max(0, x - dx):x + dx + 1] = -1
        if peak - float(scores.max()) < self.ambiguity_margin:
            return None
        return Detection(frame.id, (x0 + x + width / 2) / frame.width,
                         (y0 + y + height / 2) / frame.height, peak)


def numbers(values, n, lo, hi):
    return (isinstance(values, list) and len(values) == n and all(
        type(value) in (int, float) and lo <= value <= hi for value in values
    ))


def load_profile(path, *, continuous=False):
    with path.open("rb") as file:
        raw = file.read(8193)
    if len(raw) > 8192:
        raise ValueError("视觉配置过大")
    profile = json.loads(raw)
    expected = {"roi", "threshold", "ambiguityMargin"}
    expected |= {"maxHoldMs"} if continuous else {"start", "end", "durationMs"}
    if not isinstance(profile, dict) or set(profile) != expected:
        raise ValueError("视觉配置字段必须是 " + "、".join(sorted(expected)))
    if (not numbers(profile["roi"], 4, 0, 1)
            or not profile["roi"][0] < profile["roi"][2] or not profile["roi"][1] < profile["roi"][3]
            or not numbers([profile["threshold"]], 1, 0.5, 1)
            or not numbers([profile["ambiguityMargin"]], 1, 0.01, 1)):
        raise ValueError("视觉配置坐标或阈值超出允许范围")
    if continuous:
        if type(profile["maxHoldMs"]) is not int or not 200 <= profile["maxHoldMs"] <= 25000:
            raise ValueError("maxHoldMs 必须是 200–25000 的整数")
    elif (not numbers(profile["start"], 2, 0, 1) or not numbers(profile["end"], 2, 0, 1)
          or type(profile["durationMs"]) is not int or not 100 <= profile["durationMs"] <= 2000):
        raise ValueError("视觉配置坐标或拖动时限超出允许范围")
    return profile


def submit_gesture(stream, frame, profile):
    points = []
    for t, pair in ((0, profile["start"]), (profile["durationMs"], profile["end"])):
        x, y = pair
        points.append({"atMs": t, "x": round(x * (frame.reference_width - 1)),
                       "y": round(y * (frame.reference_height - 1))})
    return stream.post("gesture", {
        "streamId": stream.lease, "frameRef": frame.frame_ref, "backend": "input-system",
        "referenceWidth": frame.reference_width, "referenceHeight": frame.reference_height,
        "points": points,
    })


def emit(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)


def finish_control(stream, control_id, reason, evidence=None, known=None):
    status = stream.control("release", control_id=control_id)
    until = time.monotonic() + .4
    while status["state"] != "ended" and time.monotonic() < until:
        time.sleep(.02)
        status = stream.control("status", control_id=control_id)
    emit("control_result", reason=reason, control=status)
    if evidence:
        evidence.report_dispatch(status, known)
        evidence.emit("finished", reason=status.get("reason") or reason, deviceRemoved=status.get("deviceRemoved"),
                      releaseQueued=status.get("releaseQueued"))
    if (status["state"] == "ended" and status.get("reason") is None and
            status.get("deviceRemoved") is True and status.get("releaseQueued") is True):
        return 0 if reason == "duration_elapsed" else 1
    raise BridgeClientError("未能确认连续手势正常释放", status.get("reason") or "vision_control_release_failed")


def run_continuous(stream, detector, timeout, max_hold_ms, evidence=None):
    after = 0
    control_id = None
    known = {}
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            frame = stream.latest(after=after, for_control=True)
            if frame is None:
                time.sleep(.01)
                continue
            if after == 0:
                emit("ready", frameId=frame.id)
                if evidence:
                    evidence.emit("ready")
            after = frame.id
            detected = detector.detect(frame)
            if detected is None:
                if control_id is not None:
                    # Do not extrapolate or resume a pointer after losing the visual target.
                    code = finish_control(stream, control_id, "vision_target_lost", evidence, known)
                    control_id = None
                    return code
                continue
            command = "begin" if control_id is None else "update"
            try:
                result = stream.control(command, control_id=control_id, frame=frame,
                                        point=(detected.x, detected.y), score=detected.score)
            except BridgeClientError as exc:
                if exc.code != "vision_frame_stale":
                    raise
                emit("control_rejected", command=command, frameId=frame.id, code=exc.code)
                continue  # Explicit refusal: observe again; never retry or renew this frame's decision.
            control_id = result["controlId"]
            if command == "begin":
                end = time.monotonic() + max_hold_ms / 1000
            if evidence:
                known[frame.id] = {"frameId": frame.id, "epoch": frame.epoch, "command": command,
                                   "x": detected.x, "y": detected.y, "score": detected.score}
                evidence.report_dispatch(result, known)
                while len(known) > 8:
                    del known[next(iter(known))]
            emit("control_observation", command=command, frameId=frame.id, epoch=frame.epoch,
                 captureTick=frame.captured_tick, clockHz=frame.clock_hz,
                 x=detected.x, y=detected.y, score=detected.score, control=result)
        if control_id is not None:
            code = finish_control(stream, control_id, "duration_elapsed", evidence, known)
            control_id = None
            return code
        emit("error", code="vision_target_timeout" if after else "vision_stream_timeout")
        return 1
    except BridgeClientError as exc:
        if control_id is not None:
            try:
                status = stream.control("status", control_id=control_id)
            except BridgeClientError:
                pass
            else:
                if status["state"] == "ended":
                    emit("control_result", reason=status.get("reason") or exc.code, control=status)
                    if evidence:
                        evidence.report_dispatch(status, known)
                        evidence.emit("finished", reason=status.get("reason") or exc.code,
                                      deviceRemoved=status.get("deviceRemoved"), releaseQueued=status.get("releaseQueued"))
                    control_id = None
                    return 1
        raise
    finally:
        if control_id is not None:
            try:
                stream.control("cancel", control_id=control_id)
            except BridgeClientError:
                pass  # The Bridge watchdog is independent of this worker.


def run(args):
    profile = load_profile(args.profile, continuous=args.continuous)
    detector = TemplateDetector(args.template, profile["roi"], profile["threshold"], profile["ambiguityMargin"])
    info = discover(args.project)
    client = BridgeClient(info.base_url, info.token, timeout_seconds=2)
    route = "vision/v1/control" if args.continuous else "vision/v1/gesture"
    require_bridge_route(client, "realtime-vision-v1", "POST", route)
    pointer = client.get("game-view-gesture/status")
    backends = pointer.get("continuousBackends" if args.continuous else "backends", [])
    if (not pointer.get("ready") or pointer.get("busy") or pointer.get("activeJobId")
            or "input-system" not in backends):
        raise BridgeClientError("真实玩家指针未就绪", pointer.get("reason") or "not_ready")
    stream = VisionStream(client)
    ready = False
    stream.start(args.session_id)
    try:
        if args.continuous:
            evidence = VisionEvidence(Path(info.project_path), args.session_id) if getattr(args, "record_evidence", False) else None
            return run_continuous(stream, detector, args.timeout, profile["maxHoldMs"], evidence)
        after = 0
        end = time.monotonic() + args.timeout
        while time.monotonic() < end:
            frame = stream.latest(after=after)
            if frame is None:
                time.sleep(.01)
                continue
            after = frame.id
            if not ready:
                emit("ready", frameId=after)
                ready = True
            detected = detector.detect(frame)
            if detected is None:
                continue
            emit("detected", frameId=after, captureTick=frame.captured_tick, clockHz=frame.clock_hz,
                 x=detected.x, y=detected.y, score=detected.score)
            result = submit_gesture(stream, frame, profile)
            if result.get("ok") is not True:
                raise BridgeClientError("实时拖动请求已被拒绝", result.get("code") or "vision_dispatch_rejected")
            emit("submitted", frameId=after, jobId=result["jobId"])
            job = wait_for_job(args.project, result["jobId"], timeout_seconds=5, poll_interval=.05,
                               initial_info=info, raise_on_failure=False)
            emit("gesture_result", frameId=after, job=job)
            return 0 if job.get("status") == "succeeded" else 1
        emit("error", code="vision_target_timeout" if ready else "vision_stream_timeout")
        return 1
    finally:
        try:
            stream.close()
        except BridgeClientError:
            pass  # Bridge expiry is independent of worker cleanup.


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", required=True, type=Path)
    cli.add_argument("--session-id", required=True)
    cli.add_argument("--profile", required=True, type=Path)
    cli.add_argument("--template", required=True, type=Path)
    cli.add_argument("--continuous", action="store_true", help="持续追踪目标位置，丢失目标就松开")
    cli.add_argument("--record-evidence", action="store_true", help="在当前会话留存最近的动作元数据，不保存画面")
    cli.add_argument("--timeout", type=float, default=8)
    args = cli.parse_args()
    if not 1 <= args.timeout <= 60:
        cli.error("--timeout 必须是 1–60 秒")
    if args.record_evidence and not args.continuous:
        cli.error("--record-evidence 需要 --continuous")
    try:
        return run(args)
    except ImportError:
        emit("error", code="vision_dependency_missing")
        return 1
    except BridgeClientError as exc:
        emit("error", code=exc.code)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        emit("error", code=type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
