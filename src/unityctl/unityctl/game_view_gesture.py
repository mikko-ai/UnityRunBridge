"""Explicit, bounded player pointer gesture; never falls back to UGUI or OS input."""

import json
import re
from pathlib import Path

from unityctl.client import BridgeClient, BridgeClientError, require_bridge_route
from unityctl.discovery import discover
from unityctl.jobs import JobEditorExited, JobTimeout, wait_for_job

CAPABILITY = "game-view-gesture"
_PREFIX = CAPABILITY + "/"
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
_JOB = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_FRAME_TOKEN = re.compile(r"[0-9a-f]{32}")


def valid_frame_token(value: object) -> bool:
    return isinstance(value, str) and _FRAME_TOKEN.fullmatch(value) is not None


def read_trajectory(path: Path) -> dict:
    if not path.is_file():
        raise ValueError("手势轨迹必须是本地普通 JSON 文件")
    with path.open("rb") as stream:
        raw = stream.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError("手势轨迹文件不能超过 64 KiB")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("手势轨迹不是合法的 JSON") from exc
    if not isinstance(value, dict) or set(value) != {"referenceWidth", "referenceHeight", "points"}:
        raise ValueError("手势轨迹需要 referenceWidth、referenceHeight 和 points")
    width, height, points = value["referenceWidth"], value["referenceHeight"], value["points"]
    if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
        raise ValueError("参考尺寸必须为有效整数")
    if not isinstance(points, list) or not 2 <= len(points) <= 128:
        raise ValueError("手势轨迹需要 2–128 个点")
    previous = -1
    for index, point in enumerate(points):
        if not isinstance(point, dict) or set(point) != {"atMs", "x", "y"}:
            raise ValueError("手势轨迹点需要 atMs、x、y")
        at, x, y = point["atMs"], point["x"], point["y"]
        if (type(at) is not int or not previous < at <= 10000 or not index and at != 0
                or type(x) not in (int, float) or not 0 <= x <= width - 1
                or type(y) not in (int, float) or not 0 <= y <= height - 1):
            raise ValueError("轨迹需从 0 ms 开始、时间严格递增、坐标位于参考画面内")
        previous = at
    if previous < 100:
        raise ValueError("手势计划至少持续 100 ms")
    return value


def _job_id(value: str) -> str:
    if not isinstance(value, str) or not _JOB.fullmatch(value) or value in (".", ".."):
        raise ValueError("手势任务 ID 无效")
    return value


def _cancel(client: BridgeClient, job_id: str) -> bool:
    try:
        return client.post(_PREFIX + "cancel", {"jobId": job_id}).get("ok") is True
    except (BridgeClientError, OSError):
        return False


def run(args, project: Path) -> dict:
    action = args.gesture_action
    if action == "focus" and not args.confirm:
        return {"ok": False, "code": "game_view_focus_confirmation_required", "message": "聚焦需要 --confirm"}
    if action == "run":
        if not _NAME.fullmatch(args.backend):
            raise ValueError("需显式指定有效的玩家输入后端名")
        path = getattr(args, "gesture_payload", None) or read_trajectory(args.trajectory)
        frame_token = getattr(args, "frame_token", None)
        if not valid_frame_token(frame_token):
            return {"ok": False, "code": "gesture_frame_required",
                    "message": "先运行 snapshot，并通过 --frame-token 传入该截图的 gestureFrameToken"}
    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    if action == "status" and args.job_id:
        response = client.get_job(_job_id(args.job_id))
        if (response.get("job") or {}).get("kind") != CAPABILITY:
            return {"ok": False, "code": "pointer_job_not_found", "message": "指定任务不是 Game View 手势"}
        return response
    if action == "status":
        require_bridge_route(client, CAPABILITY, "GET", _PREFIX + "status")
        return client.get(_PREFIX + "status")
    if action == "focus":
        require_bridge_route(client, CAPABILITY, "POST", _PREFIX + "focus")
        return client.post(_PREFIX + "focus", {"confirm": True})
    if action == "cancel":
        require_bridge_route(client, CAPABILITY, "POST", _PREFIX + "cancel")
        return client.post(_PREFIX + "cancel", {"jobId": _job_id(args.job_id)})
    require_bridge_route(client, CAPABILITY, "POST", _PREFIX + "start")
    accepted = client.post(_PREFIX + "start", {"backend": args.backend, **path, "frameToken": frame_token})
    if accepted.get("ok") is not True:
        return accepted
    job_id = _job_id(accepted.get("jobId"))
    if args.no_wait:
        return {"ok": True, "code": "accepted", "jobId": job_id, "status": "accepted"}
    try:
        job = wait_for_job(project, job_id, timeout_seconds=path["points"][-1]["atMs"] / 1000 + 6,
                           poll_interval=0.10, initial_info=info, raise_on_failure=False)
    except (JobTimeout, KeyboardInterrupt, BridgeClientError) as exc:
        cancelled = _cancel(client, job_id)
        reason = "gesture_interrupted" if isinstance(exc, KeyboardInterrupt) else "gesture_wait_unverified"
        return {"ok": False, "code": reason, "jobId": job_id, "cancelConfirmed": cancelled,
                "message": "等待中断；未确认结果前不要重放或切换输入后端"}
    except JobEditorExited:
        return {"ok": False, "code": "editor_exited", "jobId": job_id, "message": "Editor 已退出，手势未验收"}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    success = job.get("status") == "succeeded" and result.get("released") is True
    return {**result, "ok": success, "jobId": job_id,
            "code": "ok" if success else job.get("errorCode") or "gesture_result_unverified",
            **({"message": job.get("errorMessage") or "实际输入结果未得到验证"} if not success else {})}
