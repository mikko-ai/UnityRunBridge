"""Versioned loopback frame client. Optional OpenCV consumers depend on this, not vice versa."""

import http.client
import json
import math
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from unityctl.client import BridgeClient, BridgeClientError

_FRAME_FORMAT = "rgba8-top-left-v1"
_LEASE = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class LiveFrame:
    id: int
    epoch: int
    captured_tick: int
    clock_hz: int
    width: int
    height: int
    reference_width: int
    reference_height: int
    rgba: bytes
    frame_ref: str
    published_tick: int | None = None
    served_tick: int | None = None


def _invalid(message: str) -> BridgeClientError:
    return BridgeClientError(message, "vision_protocol_error")


def _integer(headers, name, lo, hi):
    raw = headers.get(name, "")
    if not re.fullmatch(r"[0-9]{1,19}", raw):
        raise _invalid(f"缺少有效的 {name}")
    value = int(raw)
    if not lo <= value <= hi:
        raise _invalid(f"{name} 超出允许范围")
    return value


def _read_control(response):
    payload = response.read(4097)
    if len(payload) > 4096:
        raise _invalid("实时 Bridge 返回了超长控制消息")
    try:
        reply = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _invalid("实时 Bridge 返回了无法识别的控制消息") from exc
    if not isinstance(reply, dict):
        raise _invalid("实时 Bridge 控制消息必须为 JSON 对象")
    return reply


def read_frame(response, after=0, *, require_grant=True, on_empty=None):
    if response.getheader("Content-Type", "").split(";")[0] != "application/octet-stream":
        reply = _read_control(response)
        code = reply.get("code")
        if code == "vision_no_new_frame" and reply.get("ok") is True and response.status == 200:
            if on_empty:
                on_empty("control_frame_too_old" if reply.get("reason") == "control_frame_too_old" else "no_new_frame")
            return None
        if code == "vision_backpressure" and response.status == 429:
            if on_empty:
                on_empty("backpressure")
            return None
        raise BridgeClientError(reply.get("message") or "实时帧请求失败", code or "vision_http_error")

    if response.status != 200 or response.getheader("X-Vision-Format") != _FRAME_FORMAT:
        raise _invalid("实时帧类型或 HTTP 状态不正确")
    headers = response.headers
    upper = 2**63 - 1
    frame_id = _integer(headers, "X-Vision-Frame", after + 1, upper)
    epoch = _integer(headers, "X-Vision-Epoch", 1, upper)
    frame_ref = headers.get("X-Vision-Frame-Ref", "")
    if (require_grant and not _LEASE.fullmatch(frame_ref)) or (not require_grant and frame_ref):
        raise _invalid("实时帧引用缺失或格式错误")
    captured = _integer(headers, "X-Vision-Captured-Tick", 1, upper)
    published = (_integer(headers, "X-Vision-Published-Tick", captured, upper)
                 if "X-Vision-Published-Tick" in headers else None)
    served = (_integer(headers, "X-Vision-Served-Tick", published or captured, upper)
              if "X-Vision-Served-Tick" in headers else None)
    clock_hz = _integer(headers, "X-Vision-Clock-Hz", 1, upper)
    cols = _integer(headers, "X-Vision-Width", 1, 640)
    rows = _integer(headers, "X-Vision-Height", 1, 640)
    ref_cols = _integer(headers, "X-Vision-Reference-Width", cols, 16384)
    ref_rows = _integer(headers, "X-Vision-Reference-Height", rows, 16384)
    size = cols * rows * 4
    _integer(headers, "Content-Length", size, size)
    rgba = response.read(size)
    if len(rgba) != size:
        raise _invalid("实时帧像素数据不完整")
    return LiveFrame(frame_id, epoch, captured, clock_hz, cols, rows, ref_cols, ref_rows, rgba, frame_ref,
                     published, served)


def _origin(client):
    parts = urlsplit(client.base_url)
    if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port
            or parts.path not in ("", "/") or parts.username or parts.password or parts.query or parts.fragment):
        raise _invalid("实时帧端点必须是本机 Unity Bridge")
    return parts


def read_preview(response, after, expected_scope):
    frame = read_frame(response, after, require_grant=False)
    if frame is None:
        return None
    headers = response.headers
    scope = headers.get("X-Vision-View-Scope", "")
    if not _LEASE.fullmatch(scope) or (expected_scope and expected_scope != scope):
        raise _invalid("预览不属于原会话实例")
    age = _integer(headers, "X-Vision-Age-Ms", 0, 10000)
    state = headers.get("X-Vision-Control-State")
    raw_reason = headers.get("X-Vision-Control-Reason", "")
    mode = headers.get("X-Vision-Action")
    mini = {"id": frame.id, "epoch": frame.epoch, "width": frame.width, "height": frame.height,
            "capturedTick": frame.captured_tick, "ageMs": age}
    if "X-Vision-Player-Frame" in headers:
        mini["playerFrame"] = _integer(headers, "X-Vision-Player-Frame", 0, 2**31 - 1)
    if state in {"active", "releasing", "ended"}:
        mini["controlState"] = state
        if re.fullmatch(r"[a-z_]{1,48}", raw_reason):
            mini["controlReason"] = raw_reason
    if mode in {"begin", "update"}:
        action_id = _integer(headers, "X-Vision-Action-Frame", 1, frame.id)
        epoch = _integer(headers, "X-Vision-Action-Epoch", frame.epoch, frame.epoch)
        x, y = (float(headers.get("X-Vision-Action-" + axis, "nan")) for axis in ("X", "Y"))
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise _invalid("预览动作坐标无效")
        action = {"command": mode, "frameId": action_id, "epoch": epoch, "x": x, "y": y, "delivery": "queued"}
        score = float(headers.get("X-Vision-Score", "nan"))
        if math.isfinite(score) and 0 <= score <= 1:
            action.update(score=score, rule="roi-template")
        mini["action"] = action
    return scope, mini, frame.rgba


def fetch_preview(client: BridgeClient, session_id: str, after: int, expected_scope: str | None):
    origin = _origin(client)
    query = {"sessionId": session_id, "after": after}
    if expected_scope:
        query["scope"] = expected_scope
    # A preview makes no mutating request and receives no dispatch frame grant or stream lease.
    connection = http.client.HTTPConnection(origin.hostname, origin.port, timeout=.65)
    try:
        connection.request("GET", "/vision/v1/preview?" + urlencode(query),
                           headers={"X-Bridge-Token": client.token})
        with connection.getresponse() as response:
            if response.status == 429:
                return None
            return read_preview(response, after, expected_scope)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise BridgeClientError("无法读取本机实时预览", "vision_transport_error") from exc
    finally:
        connection.close()


class VisionStream:
    """One authenticated stream for one active Bridge session. No proxy or redirect."""

    def __init__(self, client: BridgeClient):
        parts = _origin(client)
        self.client = client
        self.connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=2)
        self.lease = None
        self.last_empty_reason: str | None = None

    def start(self, session_id: str, *, fps: int = 20, long_edge: int = 384):
        reply = self.post("start", {
            "sessionId": session_id, "fps": fps, "longEdge": long_edge,
        })
        lease = reply.get("streamId")
        if not isinstance(lease, str) or not _LEASE.fullmatch(lease) or reply.get("sessionId") != session_id:
            raise _invalid("实时帧会话响应不匹配")
        self.lease = lease

    def post(self, action, payload):
        if action not in {"start", "stop", "gesture", "control"}:
            raise _invalid("未知的实时帧操作")
        try:
            self.connection.request("POST", f"/vision/v1/{action}", body=json.dumps(payload), headers={
                "X-Bridge-Token": self.client.token, "Content-Type": "application/json",
            })
            with self.connection.getresponse() as response:
                if 300 <= response.status < 400:
                    raise _invalid("实时 Bridge 不允许重定向")
                reply = _read_control(response)
                if response.status == 200 and reply.get("ok") is True:
                    return reply
                raise BridgeClientError(reply.get("message") or "实时 Bridge 请求被拒绝",
                                        reply.get("code") or "vision_http_error")
        except (OSError, http.client.HTTPException) as exc:
            self.connection.close()
            raise BridgeClientError("本机实时 Bridge 请求失败", "vision_transport_error") from exc

    def control(self, command, *, control_id=None, frame=None, point=None, score=None):
        if self.lease is None or command not in {"begin", "update", "release", "cancel", "status"}:
            raise _invalid("实时控制命令或帧会话无效")
        payload = {"command": command, "streamId": self.lease}
        if command != "begin":
            if not isinstance(control_id, str) or not _LEASE.fullmatch(control_id):
                raise _invalid("实时控制租约无效")
            payload["controlId"] = control_id
        else:
            payload["backend"] = "input-system"
        if command in {"begin", "update"}:
            if frame is None or point is None:
                raise _invalid("实时控制输入必须由当前观察帧支持")
            payload.update(frameRef=frame.frame_ref, x=point[0], y=point[1])
            if score is not None:
                payload["matcherScore"] = score
        result = self.post("control", payload)
        reply_id = result.get("controlId")
        if (not isinstance(reply_id, str) or not _LEASE.fullmatch(reply_id)
                or (control_id is not None and reply_id != control_id)
                or result.get("state") not in {"active", "releasing", "ended"}
                or (command == "begin" and result.get("state") != "active")):
            raise _invalid("实时控制 Bridge 响应与租约不匹配")
        return result

    def latest(self, *, after: int = 0, for_control: bool = False) -> LiveFrame | None:
        self.last_empty_reason = None
        if self.lease is None:
            raise _invalid("实时帧会话尚未开启")
        try:
            query = {"after": after, **({"intent": "control"} if for_control else {})}
            self.connection.request("GET", "/vision/v1/latest?" + urlencode(query), headers={
                "X-Bridge-Token": self.client.token, "X-Vision-Stream": self.lease,
            })
            with self.connection.getresponse() as response:
                return read_frame(response, after, on_empty=self._remember_empty)
        except (OSError, http.client.HTTPException) as exc:
            self.connection.close()
            raise BridgeClientError("读取本机实时帧失败", "vision_transport_error") from exc

    def _remember_empty(self, reason: str) -> None:
        self.last_empty_reason = reason

    def close(self):
        try:
            if self.lease is not None:
                lease, self.lease = self.lease, None
                self.post("stop", {"streamId": lease})
        finally:
            self.connection.close()
