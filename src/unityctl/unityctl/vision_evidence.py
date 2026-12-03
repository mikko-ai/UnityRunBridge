"""Optional, bounded metadata-only history. No frame, token, or private input is persisted."""

import json
import math
import re
import tempfile
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

FILENAME = "vision-evidence.json"
_SESSION = re.compile(r"[\w.-]{1,160}")
_REASON = re.compile(r"[a-z_]{1,48}")
_MAX_ROWS = 24


def session_directory(project: Path, session_id: str) -> Path:
    if not _SESSION.fullmatch(session_id) or session_id in {".", ".."}:
        raise ValueError("无效的视觉证据会话 ID")
    state = project / ".unity-agent"
    sessions = state / "sessions"
    session = sessions / session_id
    if any(path.is_symlink() or not path.is_dir() for path in (state, sessions, session)):
        raise ValueError("视觉证据需要已存在的本机会话目录")
    return session


def _annotation(row):
    if not isinstance(row, dict):
        return None
    kind, stamp = row.get("type"), row.get("at")
    if kind not in ("ready", "dispatch", "finished") or not isinstance(stamp, str) or len(stamp) > 40:
        return None
    safe = {"type": kind, "at": stamp}
    if kind == "dispatch":
        frame, epoch = row.get("frameId"), row.get("epoch")
        if not all(type(x) is int and 1 <= x < 2**53 for x in (frame, epoch)):
            return None
        point = (row.get("x"), row.get("y"), row.get("score"))
        if not all(type(x) in (int, float) and 0 <= x <= 1 and math.isfinite(x) for x in point):
            return None
        if row.get("command") not in ("begin", "update"):
            return None
        safe.update(frameId=frame, epoch=epoch, x=point[0], y=point[1], score=point[2],
                    command=row["command"], rule="roi-template", delivery="queued", playerResult="unverified")
    if kind == "finished":
        reason = row.get("reason")
        if not isinstance(reason, str) or not _REASON.fullmatch(reason):
            return None
        safe.update(reason=reason, deviceRemoved=row.get("deviceRemoved") is True,
                    releaseQueued=row.get("releaseQueued") is True, playerResult="unverified")
    return safe


def parse_vision_evidence(raw: bytes, expected_session: str):
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("version") != 1 or value.get("sessionId") != expected_session:
        return None
    rows = value.get("events")
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_ROWS:
        return None
    safe = [_annotation(row) for row in rows]
    return safe if all(row is not None for row in safe) else None


class VisionEvidence:
    def __init__(self, project: Path, session_id: str):
        self.session = session_directory(project, session_id)
        self.rows = deque(maxlen=_MAX_ROWS)
        self.last_write = 0.0
        self.last_dispatch = 0

    def emit(self, kind, **fields):
        row = _annotation({"type": kind, "at": datetime.now(timezone.utc).isoformat(), **fields})
        if row is None:
            return
        self.rows.append(row)
        now = time.monotonic()
        if kind == "dispatch" and now < self.last_write + .20:
            return  # Preview/dispatch never waits for a per-frame write.
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.session, delete=False) as f:
                tmp = Path(f.name)
                json.dump({"version": 1, "sessionId": self.session.name, "events": list(self.rows)}, f,
                          separators=(",", ":"))
            tmp.replace(self.session / FILENAME)
            self.last_write = now
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def report_dispatch(self, status, observations):
        frame = status.get("lastQueuedFrameId")
        if type(frame) is not int or frame <= self.last_dispatch or frame not in observations:
            return
        self.last_dispatch = frame
        self.emit("dispatch", **observations[frame])
