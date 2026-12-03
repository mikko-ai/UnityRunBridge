"""Foreground benchmark harness, used only with repository-owned Unity fixtures."""

import json
import random
import time
from pathlib import Path

from unityctl.client import BridgeClient, BridgeClientError
from unityctl.discovery import discover
from unityctl.jobs import wait_for_job
from unityctl.realtime_vision import LiveFrame, VisionStream
from unityctl.realtime_vision_worker import TemplateDetector

GROUPS = ("snapshot", "stream", "control", "control-watch")
_GAIN = .075
_NOT_READY = {"game_view_application_background", "game_view_not_focused", "game_view_paused",
              "game_view_not_primary", "not_in_play_mode", "game_view_unavailable"}


def order(seed, index):
    """Rotate measured order; all groups for this seed see the same cue/layout."""
    return GROUPS[index % len(GROUPS):] + GROUPS[:index % len(GROUPS)]


def seeds(offset, count):
    rng = random.Random(18394327)
    # Generate from the same fixed sequence even for a partial collection.
    return rng.sample(range(1, 2**31), 4096)[offset:offset + count]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def write_trigger(project, seed):
    window = project / "vision-benchmark-window.json"
    window.unlink(missing_ok=True)
    pending = project / "vision-benchmark.pending"
    pending.write_text(str(seed))
    pending.replace(project / "vision-benchmark.request")
    return window


def window_result(path, seed):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if path.is_file():
            result = json.loads(path.read_bytes())
            if result["seed"] != seed:
                raise ValueError("fixture window seed changed")
            return result
        time.sleep(.012)
    raise TimeoutError("fixture did not close the benchmark window")


def player_rows(project):
    path = project / "vision-player-input.jsonl"
    if not path.is_file():
        return []
    return [json.loads(row) for row in path.read_text().split("\n")[:-1] if row]


def template_at(project):
    path = project / "benchmark-cue.ppm"
    colors = ((255, 0, 255), (0, 255, 0))
    pattern = (1, 0, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0)
    path.write_bytes(b"P6\n24 24\n255\n" + bytes(
        channel for y in range(24) for x in range(24)
        for channel in colors[pattern[(y // 6) * 4 + x // 6]]
    ))
    return TemplateDetector(path, [.15, .47, .85, .67], .75, .08)


def visible_frame(frame):
    def channel(x, y, index):
        return frame.rgba[4 * (int(y * frame.height) * frame.width + int(x * frame.width)) + index]
    if channel(.057, .062, 0) < 200 or channel(.93, .89, 2) < 200:
        return None
    return sum(1 << i for i in range(16) if channel(.105 + i * .036, .062, 0) > 200)


def finish_live(stream, control_id):
    result = stream.control("release", control_id=control_id)
    end = time.monotonic() + .35
    while result["state"] != "ended" and time.monotonic() < end:
        time.sleep(.02)
        result = stream.control("status", control_id=control_id)
    return result


def run_live_window(stream, detector, group, stop, cursor, trace, window):
    watch_only = group == "stream"
    card = None
    lost = False
    last_queued = 0
    seen = {}
    ack_cursor = 0

    def acknowledge(reply):
        nonlocal ack_cursor, last_queued
        last_queued = int(reply.get("lastQueuedFrameId") or 0)
        if last_queued > ack_cursor and last_queued in seen:
            ack_cursor = last_queued
            trace["dispatch"].append({**seen[last_queued], "queuedTick": reply.get("lastQueuedTick")})

    polling = trace["polling"] = {"noFramePolls": 0, "maxNoFramePollMs": 0.0, "emptyByReason": {}}

    def latest():
        started = time.monotonic()
        sample = stream.latest(after=cursor, for_control=True)
        elapsed = (time.monotonic() - started) * 1000
        if sample is None:
            polling["noFramePolls"] += 1
            polling["maxNoFramePollMs"] = max(polling["maxNoFramePollMs"], elapsed)
            reason = getattr(stream, "last_empty_reason", None) or "unreported"
            counts = polling["emptyByReason"]
            counts[reason] = counts.get(reason, 0) + 1
            return None, None
        row = {"id": sample.id, "epoch": sample.epoch, "capturedTick": sample.captured_tick,
               "publishedTick": sample.published_tick, "servedTick": sample.served_tick,
               "clockHz": sample.clock_hz, "visiblePlayerFrame": visible_frame(sample),
               "latestRoundTripMs": elapsed, "skippedFrameIds": max(0, sample.id - cursor - 1)}
        trace["frames"].append(row)
        return sample, row

    try:
        while time.monotonic() < stop and not window.is_file():
            sample, row = latest()
            if sample is None:
                time.sleep(.010)
                continue
            cursor = sample.id
            visible = row["visiblePlayerFrame"]
            if watch_only or lost:
                continue
            detection_start = time.monotonic()
            detection = detector.detect(sample)
            row["detectMs"] = (time.monotonic() - detection_start) * 1000
            row["detectionFound"] = detection is not None
            if detection is None:
                if card is not None:
                    lost = True
                    terminal = finish_live(stream, card)
                    acknowledge(terminal)
                    trace["terminal"] = terminal
                    card = None
                continue
            point = (detection.x, detection.y)
            seen[sample.id] = {"frameId": sample.id, "epoch": sample.epoch, "capturedTick": sample.captured_tick,
                               "clockHz": sample.clock_hz, "point": point, "visiblePlayerFrame": visible}
            control_start = time.monotonic()
            try:
                result = stream.control("begin" if card is None else "update", control_id=card,
                                        frame=sample, point=point, score=detection.score)
            except BridgeClientError as error:
                row["controlRejection"] = error.code
                trace["rejections"].append(error.code)
                if error.code == "vision_frame_stale":
                    continue  # Rejected before dispatch. Only a different fresh observation can continue.
                raise
            finally:
                row["controlRoundTripMs"] = (time.monotonic() - control_start) * 1000
            card = result["controlId"]
            acknowledge(result)
    finally:
        if card is not None:
            try:
                terminal = finish_live(stream, card)
                acknowledge(terminal)
                trace["terminal"] = terminal
                if terminal.get("state") != "ended":
                    stream.control("cancel", control_id=card)
            except BridgeClientError as error:
                trace["rejections"].append(error.code)
    # A frame from the tail of the observed window can be published after the target closes.
    # Drain only for measurement, with no new action, and filter by source timestamp in associate().
    drain_until = time.monotonic() + .10
    while time.monotonic() < drain_until:
        sample, _ = latest()
        if sample is None:
            time.sleep(.01)
            continue
        cursor = sample.id


def run_snapshot_window(project, detector, client, info, began, stop, snapshot, trace):
    # This is the fastest scripted old path: one PNG and one decision; no invented VLM delay.
    time.sleep(max(0, began + .135 - time.monotonic()))
    trace["snapshotAttempted"] = True
    request_time = time.monotonic()
    try:
        data = snapshot(project, "snapshot", "--max-long-edge", 384)
    finally:
        trace["snapshotWallMs"] = (time.monotonic() - request_time) * 1000
    raw = detector.cv2.imread(str(data["path"]), detector.cv2.IMREAD_COLOR)
    if raw is None or not data.get("gestureFrameToken"):
        trace["rejections"].append("snapshot_frame_unavailable")
        return
    image = detector.cv2.cvtColor(raw, detector.cv2.COLOR_BGR2RGBA)
    width, height = data["referenceScreen"]["width"], data["referenceScreen"]["height"]
    frame = LiveFrame(0, 0, 0, 0, image.shape[1], image.shape[0], width, height, image.tobytes(), "")
    seen = visible_frame(frame)
    trace["frames"].append({"id": 0, "visiblePlayerFrame": seen})
    detected = detector.detect(frame)
    if detected is None or seen is None or time.monotonic() >= stop:
        return
    point = detected.x, detected.y
    delta = _GAIN if detected.x < .5 else -_GAIN
    at = lambda nx: {"x": round(nx * (width - 1)), "y": round(detected.y * (height - 1))}
    job = client.post("game-view-gesture/start", {
        "backend": "input-system", "referenceWidth": width, "referenceHeight": height,
        "frameToken": data["gestureFrameToken"], "points": [{"atMs": 0, **at(detected.x)},
                                                          {"atMs": 120, **at(detected.x + delta)}],
    })
    trace["dispatch"].append({"kind": "snapshot", "visiblePlayerFrame": seen, "point": point})
    trace["terminal"] = wait_for_job(project, job["jobId"], timeout_seconds=3,
                                     poll_interval=.025, initial_info=info, raise_on_failure=False)


def associate(trial, trace, played, group, residual):
    """Only independent player input at the expected coordinates proves a frame/action association."""
    clock = trial["clockHz"]
    start, stop = trial["cueTick"], trial["stopTick"]
    if not start or stop <= start:
        return {"status": "unavailable", "reason": "fixture_not_rendered", "residualDevices": residual}
    width, height = trial["width"], trial["height"]
    sign = trial["sign"]
    visible = {row["id"] & 65535: row for row in trial["frames"] if row["visibleTick"]}
    input_rows = [row for row in played if row["virtualSource"]]
    down = next((row for row in input_rows if start <= row["tick"] <= stop and row["state"] == "down"), None)
    unexpected = len([r for r in input_rows if r["tick"] < start and r["state"] != "up"])
    if group == "stream":
        unexpected += len([r for r in input_rows if r["tick"] >= start and r["state"] != "up"])
    if down:
        unexpected += max(sum(row["state"] == "down" for row in input_rows if row["tick"] >= start) - 1, 0)
    origin = None
    for maybe in trace["dispatch"] if down else []:
        shown = visible.get(maybe["visiblePlayerFrame"])
        if shown is None or (shown["visibleTick"] < start and shown["id"] != trial.get("cueFrame")):
            continue
        point = maybe["point"]
        if not (abs(down["x"] - point[0] * (width - 1)) <= 1.5
                and abs(down["y"] - (1 - point[1]) * (height - 1)) <= 1.5):
            continue
        if maybe.get("kind") == "snapshot":
            origin = shown["visibleTick"]
        elif type(maybe.get("queuedTick")) is int and 0 <= down["tick"] - maybe["queuedTick"] <= clock // 20:
            origin = maybe["capturedTick"]
        if origin is not None and start - clock // 30 <= origin <= down["tick"]:
            break
        origin = None
    response = None
    if down is not None:
        response = next((row for row in input_rows if down["tick"] < row["tick"] <= stop and row["state"] == "move"
                         and row["delta"] * sign > 1 and (row["target"] - down["target"]) * sign > .01), None)
    up = down is not None and any(row["tick"] > down["tick"] and row["state"] == "up" for row in input_rows)
    frames = [f for f in trace["frames"] if f.get("capturedTick") and start <= f["capturedTick"] <= stop
              and f["visiblePlayerFrame"] in visible]
    if group == "snapshot" and trace["frames"] and trace["frames"][0].get("visiblePlayerFrame") in visible:
        measured_frame_count = 1
    else:
        measured_frame_count = len(frames)
    rejected = trace["rejections"]
    status = ("unavailable" if any(code in _NOT_READY for code in rejected)
              else "not_executed" if group == "stream" and not unexpected and not rejected
              else "hit" if origin and response and up and residual == 0 and not unexpected
              else "rejected" if rejected else "miss")
    return {"status": status, "frameMatched": origin is not None, "playerConsumed": down is not None,
            "gameVerified": response is not None,
            "sourceToConsumedMs": (down["tick"] - origin) * 1000 / clock if origin else None,
            "cueToGameMs": (response["tick"] - start) * 1000 / clock if response else None,
            "frames": measured_frame_count, "frameWindowMs": (stop - start) * 1000 / clock,
            "playerFrameMs": [f["frameMs"] for f in trial["frames"] if start <= f["updateTick"] <= stop],
            "unexpectedInputs": unexpected, "residualDevices": residual, "releaseConsumed": up is True,
            "resource": {k: trial[k] for k in ("managedBefore", "managedAfter", "unityBefore", "unityAfter")}}


def associate_watch(trial, trace):
    """Check that Watch and control saw the same rendered frame in the measured window."""
    watch = trace.get("watch") or {}
    frames = watch.get("frames", [])
    if not trial or not trial.get("cueTick"):
        return {"watchFrames": 0, "watchMatchedFrames": 0, "watchFrameMismatches": 0,
                "watchErrors": watch.get("errors", [])}
    start, stop = trial["cueTick"], trial["stopTick"]
    visible = {row["id"] for row in trial["frames"] if row["visibleTick"]}
    controller = {(frame["epoch"], frame["id"]): frame for frame in trace["frames"]
                  if "epoch" in frame and "id" in frame}
    count = matched = mismatched = 0
    for frame in frames:
        tick = frame.get("capturedTick", 0)
        if not start <= tick <= stop:
            continue
        count += 1
        player_frame = frame.get("playerFrame")
        other = controller.get((frame.get("epoch"), frame.get("id")))
        # The loopback Watch reader independently verifies the full player's frame
        # number header against the low 16 bits actually rendered in the pixels.
        if player_frame not in visible:
            mismatched += 1
        elif other is not None:
            if other["capturedTick"] == tick and other["visiblePlayerFrame"] == (player_frame & 65535):
                matched += 1
            else:
                mismatched += 1
    return {"watchFrames": count, "watchMatchedFrames": matched, "watchFrameMismatches": mismatched,
            "watchErrors": watch.get("errors", [])}


def first_frame(stream):
    until = time.monotonic() + 3
    while time.monotonic() < until:
        frame = stream.latest(for_control=True)
        if frame is not None:
            return frame.id
        time.sleep(.01)
    raise TimeoutError("no fresh frame before benchmark window")


def wait_for_stable_game_view(client, seconds, *, stable_seconds=1.5):
    """Wait before any session or cue; never activate a window or resume an interrupted trial."""
    deadline = time.monotonic() + seconds
    ready_since = None
    state = {}
    while time.monotonic() < deadline:
        state = client.get("game-view-gesture/status")
        now = time.monotonic()
        if state.get("ready") is True and not state.get("busy") and not state.get("activeJobId"):
            ready_since = now if ready_since is None else ready_since
            if now < deadline and now - ready_since >= stable_seconds:
                return
        else:
            ready_since = None
        time.sleep(.15)
    raise RuntimeError(f"foreground not stable before the first window ({state.get('reason') or 'readiness_timeout'})")


def run_fixture(project, title, *, count, offset, focus_timeout, cli, control_reply, watch_capture, launch_started):
    info = discover(project)
    client = BridgeClient(info.base_url, info.token, timeout_seconds=2)
    size = "640x480" if title == "camera" else "480x640"
    assert control_reply(project, "vision-layout-" + size, "pointer-resize.txt") == size
    wait_for_stable_game_view(client, focus_timeout)
    editor_ready = time.monotonic()
    detector = template_at(project)
    detector_ms = (time.monotonic() - editor_ready) * 1000
    session = project / ".unity-agent" / "sessions" / "vision-benchmark"
    session.mkdir(parents=True)
    raw = project / "benchmark-raw"
    raw.mkdir()
    records = project / "vision-benchmark-trials.jsonl"
    start_seconds = time.monotonic()
    client.start_session(session.name, str(session))
    try:
        time.sleep(1.0)  # Editor remains warm; stream readiness is measured separately in every trial.
        for index, seed in enumerate(seeds(offset, count), offset):
            for group in order(seed, index):
                sample = {"fixture": title, "group": group, "seed": seed, "layout": size,
                          "raw": f"benchmark-raw/{index:04}-{group}.json"}
                trace = {"frames": [], "dispatch": [], "rejections": []}
                stream, opened, trial, after, new_input = None, False, None, None, []
                setup_start = time.monotonic()
                try:
                    # Only control-watch has an active observer; the other groups make no preview requests.
                    with watch_capture(project, session.name, group == "control-watch",
                                       report_path=None) as watched:
                        if watched is not None:
                            trace["watch"] = watched
                        state = client.get("game-view-gesture/status")
                        if not state.get("ready") or state.get("busy"):
                            raise BridgeClientError("foreground or pointer unavailable",
                                                    state.get("reason") or "interaction_busy")
                        cursor = 0
                        if group != "snapshot":
                            stream = VisionStream(client)
                            stream.start(session.name)
                            opened = True
                            cursor = first_frame(stream)
                        sample["readinessWallMs"] = (time.monotonic() - setup_start) * 1000
                        before = len(player_rows(project))
                        window = write_trigger(project, seed)
                        began = time.monotonic()
                        try:
                            if group == "snapshot":
                                run_snapshot_window(project, detector, client, info, began, began + .91, cli, trace)
                            else:
                                run_live_window(stream, detector, group, began + 1.18, cursor, trace, window)
                        finally:
                            trial = window_result(window, seed)
                            new_input = player_rows(project)[before:]
                except BridgeClientError as error:
                    trace["rejections"].append(error.code)
                except (AssertionError, OSError, RuntimeError, ValueError) as error:
                    trace["rejections"].append(type(error).__name__)
                finally:
                    if opened:
                        try:
                            stream.close()
                        except BridgeClientError as error:
                            trace["rejections"].append(error.code)
                    try:
                        after = int(control_reply(project, "inspect", "pointer-device-count.txt"))
                    except (AssertionError, ValueError):
                        pass
                if trial is not None and f"{trial['width']}x{trial['height']}" == size:
                    sample.update(associate(trial, trace, new_input, group, after))
                else:
                    sample.update(status="unavailable", reason="missing_or_mismatched_window", residualDevices=after)
                sample["rejections"] = trace["rejections"]
                if group == "snapshot":
                    sample["snapshotAttempted"] = trace.get("snapshotAttempted", False)
                    sample["snapshotWallMs"] = trace.get("snapshotWallMs")
                if group == "control-watch":
                    sample.update(associate_watch(trial, trace))
                write_json(project / sample["raw"], {"truth": trial, "player": new_input, "trace": trace})
                with records.open("a") as file:
                    file.write(json.dumps(sample, separators=(",", ":")) + "\n")
                print(f"{title} {index + 1}/{offset + count} {group}: {sample['status']}", flush=True)
                if sample["status"] == "unavailable":
                    # Leave the failure in the denominator and stop this fixture; never bypass focus.
                    raise RuntimeError(f"{title}: benchmark window invalidated: {sample.get('reason') or sample['rejections']}")
                if after != 0:
                    raise RuntimeError(f"{title}: pointer cleanup not confirmed; do not start another trial")
    finally:
        write_json(project / "vision-benchmark-environment.json",
                   {"fixture": title, "layout": size, "plannedTrialsPerGroup": count, "seedOffset": offset,
                    "unityVersion": info.unity_version, "runtimeWallSeconds": time.monotonic() - start_seconds,
                    "coldEditorStartupWallMs": (editor_ready - launch_started) * 1000,
                    "detectorInitializationMs": detector_ms,
                    "warmupSeconds": 1.0,
                    "comparison": {"snapshot": "one current PNG and deterministic scripted gesture",
                                   "stream": "newest-only frame reads without input",
                                   "control": "OpenCV continuous control, no Watch requests",
                                   "control-watch": "same controller with live read-only Watch HTTP polling"}})
        client.post("session/end", {"requiredSessionId": session.name})
