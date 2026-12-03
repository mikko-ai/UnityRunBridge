"""Read-only local view of Agent and Scenario runs and their recorded frames."""

import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote

from unityctl.client import BridgeClient, BridgeClientError
from unityctl.config import ConfigError
from unityctl.discovery import DiscoveryError, is_pid_alive, read_bridge_info
from unityctl.run_events import EVENT_FILE
from unityctl.realtime_vision import fetch_preview
from unityctl.vision_evidence import FILENAME as VISION_EVIDENCE, parse_vision_evidence, session_directory

_ASSETS = {
    "": ("index.html", "text/html; charset=utf-8"),
    "watch.css": ("watch.css", "text/css; charset=utf-8"),
    "watch.js": ("watch.js", "text/javascript; charset=utf-8"),
    "watch-live.js": ("watch-live.js", "text/javascript; charset=utf-8"),
}
_SESSION = re.compile(r"[\w.-]{1,160}")
_FRAME = re.compile(r"[\w.-]{1,160}\.png")
_EVENT_LIMIT = 2 * 1024 * 1024
_FRAME_LIMIT = 25 * 1024 * 1024
_PREVIEW_REASONS = {"vision_not_allowed", "vision_preview_unavailable", "game_view_application_background",
                    "game_view_not_focused", "game_view_paused", "game_view_editor_busy", "not_in_play_mode"}


def _valid_session_id(value: str) -> bool:
    return value not in {".", ".."} and _SESSION.fullmatch(value) is not None


def watch_command(project: Path, session_id: str) -> list[str]:
    """Copyable argv for a foreground, session-scoped Watch; contains no credentials."""
    return ["unityctl", "--project", str(project), "watch", "--session-id", session_id]


def _ordinary_file(path: Path, limit: int, *, first_line: bool = False) -> bytes:
    # A watched project's contents are not authority to read other local files.
    if path.is_symlink():
        raise OSError("symlink")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise OSError("not a regular file")
        result = stream.readline(limit + 1) if first_line else stream.read(limit + 1)
    if len(result) > limit:
        raise OSError("file too large")
    return result


def _session_directory(project: Path) -> Path | None:
    state_dir = project / ".unity-agent"
    sessions = state_dir / "sessions"
    if state_dir.is_symlink() or sessions.is_symlink() or not sessions.is_dir():
        return None
    return sessions


def select_session(project: Path, session_id: str | None = None) -> Path | None:
    if session_id is not None and not _valid_session_id(session_id):
        return None
    sessions = _session_directory(project)
    if sessions is None:
        return None
    candidates = [sessions / session_id] if session_id else sorted(sessions.iterdir(), reverse=True)
    best: Path | None = None
    started_at = float("-inf")
    for candidate in candidates:
        if best is not None and candidate.name[:17] != best.name[:17]:
            break
        if not _valid_session_id(candidate.name):
            continue
        event_path = candidate / EVENT_FILE
        if not candidate.is_symlink() and candidate.is_dir() and not event_path.is_symlink() and event_path.is_file():
            if session_id is not None:
                return candidate
            at = _started_at(event_path)
            if best is None or at > started_at:
                best, started_at = candidate, at
    return best


def _pending_status(project: Path, session_id: str) -> str:
    sessions = _session_directory(project)
    if sessions is None:
        return "missing"
    candidate = sessions / session_id
    if candidate.is_symlink() or not candidate.is_dir():
        return "missing"
    try:
        meta = json.loads(_ordinary_file(candidate / "session.json", 64 * 1024))
    except (OSError, ValueError):
        return "missing"
    if (not isinstance(meta, dict) or meta.get("sessionId") != session_id
            or meta.get("trigger") not in ("agent", "scenario")):
        return "missing"
    return "not-recorded" if meta.get("status") in ("failed", "stopped") else "waiting"


def _started_at(events: Path) -> float:
    # IDs have only second precision; within one second prefer the actual start event.
    try:
        line = _ordinary_file(events, 65536, first_line=True)
        if line.endswith(b"\n"):
            row = json.loads(line)
            if isinstance(row, dict) and row.get("type") == "run-started" and isinstance(row.get("at"), str):
                stamp = datetime.fromisoformat(row["at"])
                if stamp.tzinfo is not None:
                    return stamp.timestamp()
    except (OSError, OverflowError, ValueError):
        pass
    return float("-inf")


def read_events(session: Path) -> list[dict]:
    raw = _ordinary_file(session / EVENT_FILE, _EVENT_LIMIT)
    records = []
    # An open append may be visible before its newline; leave that row for the next poll.
    for line in raw.split(b"\n")[:-1]:
        row = json.loads(line)
        if isinstance(row, dict) and row.get("schemaVersion") == 1:
            records.append(row)
    return records


def _attach_editor(project: Path) -> dict:
    try:
        info = read_bridge_info(project)
        if info.pid > 0 and is_pid_alive(info.pid):
            response = BridgeClient(info.base_url, info.token, timeout_seconds=0.8).get_status()
            if response.get("ok") is True:
                return {"online": True, "state": response.get("editorState")}
    except (DiscoveryError, BridgeClientError, ConfigError, OSError):
        pass
    return {"online": False, "state": None}


def _run_status(events: list[dict]) -> str:
    if not events:
        return "waiting"
    if events[-1].get("type") == "run-finished":
        return events[-1].get("status", "unknown")
    if events[0].get("kind") == "agent":
        pending = events[-1]
        if pending.get("type") == "step-started":
            owner = pending.get("stepPid")
            if type(owner) is int and owner > 0 and not is_pid_alive(owner):
                return "interrupted"
        return "running"
    pid = events[0].get("runnerPid")
    if type(pid) is int and pid > 0:
        return "running" if is_pid_alive(pid) else "interrupted"
    return "unknown"


def _frame_for(project: Path, session_id: str, frame: str) -> bytes:
    session = select_session(project, session_id)
    if not session or not _FRAME.fullmatch(frame):
        raise OSError("not found")
    if not any(row.get("frame") == frame for row in read_events(session)):
        raise OSError("frame not indexed")
    artifacts = session / "artifacts"
    if artifacts.is_symlink() or not artifacts.is_dir():
        raise OSError("not a regular artifact directory")
    result = _ordinary_file(artifacts / frame, _FRAME_LIMIT)
    if not result.startswith(b"\x89PNG\r\n\x1a\n"):
        raise OSError("invalid PNG")
    return result


def _vision_evidence_for(project: Path, session_id: str | None):
    if session_id is None:
        return None
    try:
        folder = session_directory(project, session_id)
        return parse_vision_evidence(_ordinary_file(folder / VISION_EVIDENCE, 64 * 1024), session_id)
    except (OSError, ValueError, RecursionError):
        return None


class _Preview:
    def __init__(self, project: Path, session_id: str):
        self.project, self.session_id = project, session_id
        self.scope = None
        self.next_poll = 0.0
        self.lock = threading.Lock()

    def sample(self, after):
        if not self.lock.acquire(blocking=False):
            return None, "no_new_frame"
        try:
            now = time.monotonic()
            if now < self.next_poll:
                return None, "no_new_frame"
            self.next_poll = now + .1
            info = read_bridge_info(self.project)
            if info.pid <= 0 or not is_pid_alive(info.pid):
                return None, "vision_preview_unavailable"
            result = fetch_preview(BridgeClient(info.base_url, info.token), self.session_id, after, self.scope)
            if result is None:
                return None, "no_new_frame"
            self.scope, metadata, rgba = result
            metadata["ageMs"] += round((time.monotonic() - now) * 1000)
            if metadata["ageMs"] > 250:
                return None, "no_new_frame"
            return (metadata, rgba), None
        except BridgeClientError as exc:
            return None, exc.code if exc.code in _PREVIEW_REASONS else "vision_preview_unavailable"
        except (DiscoveryError, ConfigError, OSError, ValueError):
            return None, "vision_preview_unavailable"
        finally:
            self.lock.release()


def create_watch_server(project: Path, port: int = 0, session_id: str | None = None, *, realtime: bool = False):
    if session_id is not None and not _valid_session_id(session_id):
        raise ValueError("无效的会话 ID")
    if realtime and session_id is None:
        raise ValueError("实时预览必须用 --session-id 固定当前会话")
    preview = _Preview(project, session_id) if realtime else None
    key = secrets.token_urlsafe(24)
    resource = files("unityctl").joinpath("watch_assets")
    assets = {route: (resource.joinpath(filename).read_bytes(), media_type)
              for route, (filename, media_type) in _ASSETS.items()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            # Do not log secret URL paths or project identities.
            pass

        def _reply(self, status, media_type, body, *, frame_meta=None):
            self.send_response(status)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            if frame_meta is not None:
                self.send_header("X-Watch-Frame", json.dumps(frame_meta, ensure_ascii=True, separators=(",", ":")))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            expected_host = f"127.0.0.1:{self.server.server_port}"
            request, _, query = self.path.partition("?")
            prefix, separator, route = request.removeprefix("/").partition("/")
            if (self.headers.get("Host") != expected_host or not separator
                    or not prefix.isascii() or not hmac.compare_digest(prefix, key)):
                return self._reply(404, "text/plain", b"Not found")
            target = session_id
            if route.startswith("session/"):
                scope_segment, delimiter, route = route.removeprefix("session/").partition("/")
                try:
                    scoped_id = unquote(scope_segment, errors="strict")
                except ValueError:
                    return self._reply(404, "text/plain", b"Not found")
                if not delimiter or not _valid_session_id(scoped_id) or (target is not None and target != scoped_id):
                    return self._reply(404, "text/plain", b"Not found")
                target = scoped_id
            if query and route != "live-frame":
                return self._reply(404, "text/plain", b"Not found")
            if route in assets:
                body, media_type = assets[route]
                return self._reply(200, media_type, body)
            try:
                if route == "state":
                    session = select_session(project, target)
                    events = read_events(session) if session else []
                    for event in events:
                        event.pop("gestureFrameToken", None)
                    status = _pending_status(project, target) if target is not None and session is None else _run_status(events)
                    result = {"sessionId": target if target is not None else session.name if session else None,
                              "scope": "session" if target is not None else "project",
                              "status": status, "events": events, "editor": _attach_editor(project)}
                    if preview is not None:
                        result["livePreviewEnabled"] = True
                    evidence = _vision_evidence_for(project, result["sessionId"])
                    if evidence:
                        result["visionEvidence"] = evidence
                    if status == "missing" and (evidence or preview is not None):
                        try:
                            session_directory(project, target)
                            result["status"] = "vision-session"
                        except ValueError:
                            pass
                    return self._reply(200, "application/json", json.dumps(result, ensure_ascii=False).encode())
                if preview is not None and target == session_id and route == "live-frame":
                    params = parse_qs(query, strict_parsing=True, max_num_fields=1)
                    after = params.get("after", ["0"])[0]
                    if set(params) - {"after"} or not re.fullmatch(r"[0-9]{1,19}", after) or int(after) > 2**63 - 1:
                        return self._reply(400, "application/json", b'{"code":"invalid_frame_cursor"}')
                    packet, reason = preview.sample(int(after))
                    if packet is None:
                        return self._reply(200, "application/json", json.dumps({"code": reason}).encode())
                    meta, rgba = packet
                    return self._reply(200, "application/octet-stream", rgba, frame_meta=meta)
                parts = route.split("/")
                if len(parts) == 3 and parts[0] == "frame":
                    frame_session = unquote(parts[1], errors="strict")
                    if target is None or frame_session == target:
                        return self._reply(200, "image/png", _frame_for(project, frame_session, unquote(parts[2], errors="strict")))
            except (OSError, ValueError):
                if route == "state":
                    return self._reply(503, "application/json", b'{"code":"observation_unavailable"}')
            return self._reply(404, "text/plain", b"Not found")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    root = f"http://127.0.0.1:{server.server_port}/{key}/"
    return server, root if session_id is None else f"{root}session/{quote(session_id, safe='')}/"
