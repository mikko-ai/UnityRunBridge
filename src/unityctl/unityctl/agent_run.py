"""Explicit one-command-at-a-time Agent trace, consumed by the read-only Watch UI."""

import argparse
import io
import json
import os
import re
import shlex
import time
from contextlib import contextmanager, redirect_stderr
from pathlib import Path

from unityctl.agent_console import finish_capture, start_capture
from unityctl.game_view_gesture import read_trajectory, valid_frame_token
from unityctl.run_events import RunEvents, frame_name, summarize_agent_timing
from unityctl.session import create_session, format_time, update_session_status, utc_now
from unityctl.watch import read_events, select_session, watch_command

_ALLOWED = {"status", "play", "stop", "snapshot", "click-at", "hierarchy", "hit-test", "gameplay", "input",
            "game-view-gesture"}
_READ_ONLY = {"status", "hierarchy", "hit-test"}
_TIMING_CLASSES = {"play": "play-mode", "stop": "play-mode", "status": "readiness",
                   "snapshot": "capture", "hierarchy": "lookup", "hit-test": "lookup",
                   "gameplay": "probe", "click-at": "interaction", "input": "interaction",
                   "game-view-gesture": "interaction"}


class AgentRunError(ValueError):
    pass


def add_parser(subparsers):
    root = subparsers.add_parser("agent-run", help="记录 Agent 直接执行的 Unity 步骤，供 watch 实时查看")
    commands = root.add_subparsers(dest="agent_action", required=True)
    start = commands.add_parser("start")
    start.add_argument("--name", required=True)
    start.add_argument("--record-console", action="store_true", help="仅在没有活跃 Bridge 会话时采集 Unity Console")
    step = commands.add_parser("step")
    step.add_argument("--session-id", required=True)
    step.add_argument("--why", required=True, help="可公开的操作目的；不要填写秘密或私有推理")
    step.add_argument("--frame", help="坐标点击或连续手势所使用的本次运行最新截图文件名")
    step.add_argument("--expect", help="对 CLI JSON 返回值做精确比较，例如 result=\"confirm\"")
    step.add_argument("step_args", nargs=argparse.REMAINDER)
    finish = commands.add_parser("finish")
    finish.add_argument("--session-id", required=True)


@contextmanager
def _lock(session):
    path = session / "agent-step.lock"
    try:
        path.mkdir()
    except FileExistsError as exc:
        raise AgentRunError("此会话有步骤在执行或遗留了中断锁；先核对运行记录和现场，不要并发或重放操作") from exc
    try:
        yield
    finally:
        path.rmdir()


def _expectation(text):
    if text is None:
        return None
    field, sep, raw = text.partition("=")
    if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,80}", field) or "" in field.split("."):
        raise AgentRunError("--expect 需要 FIELD=JSON，路径用点分隔，例如 nodes.0.activeInHierarchy")
    try:
        expected = json.loads(raw)
        if not (expected is None or type(expected) in {str, bool, int, float}):
            raise ValueError
        # Reject NaN and infinity which are not JSON values.
        json.dumps(expected, allow_nan=False)
        return field, expected
    except ValueError as exc:
        raise AgentRunError("--expect 只接受 JSON 标量（字符串需要引号）") from exc


def _check(result, expectation):
    field, expected = expectation
    actual = result
    reason = None
    for key in field.split("."):
        if isinstance(actual, dict):
            if key not in actual:
                reason = "missing_field"
                break
            actual = actual[key]
        elif isinstance(actual, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                reason = "invalid_array_index"
                break
            if int(key) >= len(actual):
                reason = "array_index_out_of_range"
                break
            actual = actual[int(key)]
        else:
            reason = "not_container"
            break
    found = reason is None
    if not found:
        actual = None
    elif field == "matchedCount" and isinstance(result, dict) and result.get("partial") is True:
        reason = "partial_result"
    # Comparisons are typed: Python otherwise conflates booleans and numbers.
    match = reason is None and type(expected) is type(actual) and actual == expected
    verification = {"field": field, "expected": expected, "found": found, "passed": match}
    if not match:
        verification["reason"] = reason or "value_mismatch"
    if actual is None or type(actual) in {str, bool, int, float}:
        verification["actual"] = actual
    return verification


def _gesture_evidence(result, expected_size):
    if [result.get("referenceWidth"), result.get("referenceHeight")] != expected_size:
        return None
    samples = result.get("trajectory")
    if not isinstance(samples, list) or not 1 <= len(samples) <= 128:
        return None
    width, height = expected_size
    points = []
    for sample in samples:
        if not isinstance(sample, dict):
            return None
        x, y, at = sample.get("x"), sample.get("y"), sample.get("atMs")
        if (type(x) not in (int, float) or not 0 <= x < width or type(y) not in (int, float)
                or not 0 <= y < height or type(at) is not int or not 0 <= at <= 10000):
            return None
        points.append({"x": x / width, "y": y / height, "atMs": at})
    return {"points": points, "released": result.get("released") is True,
            "inputDispatched": result.get("inputDispatched") is True}


def run_agent(project: Path, args, parse, execute, error_payload):
    if args.agent_action == "start":
        if not args.name.strip() or len(args.name) > 100:
            raise AgentRunError("名称长度应为 1–100 个字符")
        session = create_session(project, args.name, None, "agent", "")
        (session.session_path / "artifacts").mkdir()
        update_session_status(session.session_path, "running", started_at=format_time(utc_now()))
        console = start_capture(project, session.session_path) if args.record_console else {"state": "not-enabled"}
        RunEvents(session.session_path).emit("run-started", {
            "kind": "agent", "name": args.name, "status": "running", "consoleCapture": console,
        })
        return {"ok": True, "sessionId": session.session_id, "sessionPath": str(session.session_path),
                "watchCommand": watch_command(project, session.session_id), "consoleCapture": console}

    session = select_session(project, args.session_id)
    if session is None:
        raise AgentRunError("找不到 Agent 会话")
    with _lock(session):
        records = read_events(session)
        if not records or records[0].get("kind") != "agent" or records[-1].get("type") == "run-finished":
            raise AgentRunError("只可追加到未结束的 Agent 会话")
        events = RunEvents(session)
        events.sequence = records[-1]["sequence"]
        console = records[0].get("consoleCapture") or {"state": "not-enabled"}
        if args.agent_action == "finish":
            finished = [row for row in records if row.get("type") == "step-finished"]
            # A series of successful commands is not by itself a verified result.
            verified = any(row.get("verification", {}).get("passed") is True for row in finished)
            failed = any(row["status"] != "passed" for row in finished)
            last_started = records[-1].get("type") == "step-started"
            status = "failed" if failed or last_started else ("passed" if verified else "unverified")
            if console["state"] == "collecting" or console.get("reason") == "start_not_confirmed":
                console = finish_capture(project, session)
            events.emit("run-finished", {"status": status, "consoleCapture": console})
            update_session_status(session, "failed" if status == "failed" else "stopped",
                                  ended_at=format_time(utc_now()))
            return {"ok": status == "passed", "code": "ok" if status == "passed" else f"agent_run_{status}",
                    "status": status, "sessionId": session.name,
                    "consoleCapture": console, "timing": summarize_agent_timing(records)}

        argv = args.step_args[1:] if args.step_args[:1] == ["--"] else args.step_args
        if not argv or argv[0] not in _ALLOWED or any(x.split("=")[0] in {"--project", "-h", "--help"} for x in argv):
            raise AgentRunError("步骤只允许运行本工程白名单中的 unityctl 命令，不接受 shell 或 --project")
        if not args.why.strip() or len(args.why) > 240 or sum(map(len, argv)) > 1000:
            raise AgentRunError("操作理由限 1–240 字，命令参数总长限 1000 字")
        action = argv[0]
        if action == "input" and (args.expect is not None or any(token.split("=")[0] == "--text" for token in argv[1:])):
            raise AgentRunError("记录内输入需使用 --text-env，不能记录输入原文或添加内联断言")
        if action == "input" and (console["state"] == "collecting" or console.get("reason") == "start_not_confirmed"):
            raise AgentRunError("会话可能正在采集 Unity Console；为避免项目回调记录输入原文，本会话不执行输入")
        expectation = _expectation(args.expect)
        if action == "gameplay" and (len(argv) != 3 or argv[1] != "invoke"):
            raise AgentRunError("监看只支持无参数的 gameplay invoke 探针，避免记录敏感参数")
        if action == "play" and any(token.split("=")[0] in {"--session", "--task"} for token in argv):
            raise AgentRunError("Agent 会话的 play 步骤不能再传 --session 或 --task")
        if action == "snapshot":
            if any(token.split("=")[0] in {"--target-directory", "--reason", "--annotate"} for token in argv):
                raise AgentRunError("snapshot 的文件目录和截图策略由当前 Agent 会话管理")
            argv = [*argv, "--target-directory", str(session / "artifacts")]
        try:
            # A malformed argument or a parser error must not dump a private input into the trace.
            with redirect_stderr(io.StringIO()):
                nested = parse(["--project", str(project), *argv])
        except SystemExit as exc:
            raise AgentRunError("子命令参数无效") from exc
        nested.project_path = project
        if action == "snapshot" and (nested.reason != "agent" or nested.annotate):
            raise AgentRunError("Agent 截图必须遵守独立截图权限，不能改用其他 reason")
        if action == "play" and (nested.session_name or nested.task):
            raise AgentRunError("Agent 会话的 play 步骤不能再传 --session 或 --task")
        if action == "input" and (getattr(nested, "text_env", None) is None or nested.text is not None):
            raise AgentRunError("记录内输入需使用 --text-env")
        if action == "stop":
            if nested.session_path or nested.latest:
                raise AgentRunError("Agent 会话的 stop 不能再传 --session-path 或 --latest")
            nested.keep_console_session = True
        gesture_action = nested.gesture_action if action == "game-view-gesture" else None
        if gesture_action == "status" and nested.job_id:
            raise AgentRunError("记录内的手势 status 只用于检查当前视口，不查询其他任务")
        if gesture_action not in {None, "run", "status", "focus"}:
            raise AgentRunError("记录内手势只允许 status、focus 或等待完成的 run")
        if gesture_action == "run":
            if nested.no_wait or expectation:
                raise AgentRunError("记录内的手势 run 必须等待完成；游戏是否响应需另做断言")
            if nested.frame_token is not None:
                raise AgentRunError("agent-run 从 --frame 自动读取截图凭据，无需传入 --frame-token")
            try:
                nested.gesture_payload = read_trajectory(nested.trajectory)
            except (ValueError, OSError) as exc:
                raise AgentRunError(str(exc)) from exc

        frame = None
        marker = None
        if action == "click-at" or gesture_action == "run":
            shot = None
            for row in reversed(records):
                if (row.get("type") != "step-finished" or row.get("action") in _READ_ONLY
                        or row.get("action") == "game-view-gesture" and row.get("timingClass") == "readiness"):
                    continue
                if row.get("action") == "snapshot" and row.get("status") == "passed":
                    shot = row
                break
            if not shot or not args.frame or args.frame != shot.get("frame"):
                raise AgentRunError("坐标操作需要 --frame 指定本会话最新截图；操作后请重新截图")
            if action == "click-at":
                expected_size = [nested.reference_width, nested.reference_height]
                if shot.get("imageSize") != [nested.image_width, nested.image_height]:
                    raise AgentRunError("点击尺寸必须与选定截图一致")
            else:
                expected_size = [nested.gesture_payload[k] for k in ("referenceWidth", "referenceHeight")]
                nested.frame_token = shot.get("gestureFrameToken")
                if not valid_frame_token(nested.frame_token):
                    raise AgentRunError("选定截图没有手势凭据；请确认 Bridge 支持截图绑定并重新截图")
            if shot.get("referenceSize") != expected_size:
                raise AgentRunError("参考尺寸必须与选定截图一致")
            frame = frame_name(session, {"path": str(session / "artifacts" / args.frame)})
            if not frame:
                raise AgentRunError("该帧已不存在，请重新截图")
            if action == "click-at" and 0 <= nested.x < nested.image_width and 0 <= nested.y < nested.image_height:
                marker = {"x": nested.x / nested.image_width, "y": nested.y / nested.image_height}
        elif args.frame:
            raise AgentRunError("--frame 只用于 click-at 或 game-view-gesture run")

        index = sum(row.get("type") == "step-started" for row in records)
        step = {"stepIndex": index, "action": action, "id": f"agent-{index + 1}", "why": args.why,
                "command": shlex.join(["unityctl", *argv])}
        if action == "input":
            step.update(why="向指定测试控件输入文本；目标和内容不记录", command="unityctl input [已脱敏]")
        events.emit("step-started", {**step, "status": "running", "stepPid": os.getpid()})
        started = time.monotonic_ns()
        try:
            result = execute(nested)
        except Exception as exc:
            result = error_payload(exc)
        except KeyboardInterrupt:
            result = {"ok": False, "code": "agent_step_interrupted", "message": "步骤中断；检查现场，不自动重试"}
        timings = {"durationMs": (time.monotonic_ns() - started) / 1_000_000, "timingClass": _TIMING_CLASSES[action]}
        if gesture_action == "status":
            timings["timingClass"] = "readiness"
        step.update(timings)
        if action == "input":
            applied = result.get("ok") is True
            result = {"ok": applied, "code": "ok" if applied else "agent_input_failed",
                      "redacted": True}
        if action == "snapshot" and result.get("ok") is True:
            if result.get("agentImageAccess") != "allow":
                result = {"ok": False, "code": "agent_image_denied", "message": "项目未允许 Agent 读取截图"}
            else:
                image = frame_name(session, result)
                if image:
                    step["frame"] = image
                    step["imageSize"] = [result.get("width"), result.get("height")]
                    reference = result.get("referenceScreen") or {}
                    step["referenceSize"] = [reference.get("width"), reference.get("height")]
                    if valid_frame_token(result.get("gestureFrameToken")):
                        step["gestureFrameToken"] = result["gestureFrameToken"]
        if action == "click-at" and result.get("ok") is True and frame and marker:
            step.update(frame=frame, marker=marker)
        if action == "game-view-gesture" and frame:
            trajectory = _gesture_evidence(result, expected_size)
            if trajectory and trajectory["inputDispatched"]:
                step.update(frame=frame, gesture=trajectory)
        passed = result.get("ok") is True
        expectation_error = None
        if expectation and passed:
            assertion_start = time.monotonic_ns()
            verification = _check(result, expectation)
            step["verification"] = verification
            timings["assertionMs"] = (time.monotonic_ns() - assertion_start) / 1_000_000
            step["assertionMs"] = timings["assertionMs"]
            passed = verification["passed"]
            if not passed:
                expectation_error = ("agent_expectation_unverified" if verification.get("reason") == "partial_result"
                                     else "agent_expectation_failed" if verification["found"]
                                     else "agent_expectation_path_invalid")
        if isinstance(result.get("clicked"), str):
            step["clicked"] = result["clicked"]
        readiness_code = None
        if gesture_action in {"status", "focus"} and result.get("ok") is True:
            if result.get("busy") is True:
                readiness_code = "interaction_busy"
            elif result.get("ready") is False:
                reason = result.get("reason")
                readiness_code = reason if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,64}", reason) else "game_view_not_ready"
            elif result.get("ready") is True and gesture_action == "status":
                readiness_code = "game_view_ready"
        step["code"] = expectation_error or readiness_code or result.get("code") or ("ok" if passed else "failed")
        events.emit("step-finished", {**step, "status": "passed" if passed else "failed"})
        return {**result, **timings, "ok": passed, "code": step["code"], "sessionId": session.name,
                **({"verification": step["verification"]} if "verification" in step else {})}
