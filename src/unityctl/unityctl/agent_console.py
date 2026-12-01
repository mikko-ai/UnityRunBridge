"""Optional, seat-safe Unity Console capture for an Agent run."""

import re
from collections.abc import Sequence
from pathlib import Path

from unityctl.client import BridgeClient, BridgeClientError
from unityctl.discovery import DiscoveryError, discover

CONSOLE = "unity-console.jsonl"


def _console_client(project: Path) -> BridgeClient:
    info = discover(project)
    return BridgeClient(info.base_url, info.token, timeout_seconds=3)


def _has_ownership_guards(client: BridgeClient) -> bool:
    version = client.get_status().get("bridgeVersion")
    return (isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version) is not None
            and tuple(map(int, version.split("."))) >= (0, 7, 0))


def start_capture(project: Path, session: Path) -> dict:
    try:
        client = _console_client(project)
        # Older Bridges may ignore requireIdleSession and replace an existing writer.
        if not _has_ownership_guards(client):
            return {"state": "unavailable", "reason": "ownership_guard_unverified"}
        result = client.post("session/start", {"sessionId": session.name, "sessionPath": str(session),
                                               "requireIdleSession": True})
        if result.get("ok") is True and result.get("sessionId") == session.name:
            return {"state": "collecting"}
        if result.get("code") == "session_busy":
            return {"state": "unavailable", "reason": "another_session_active"}
    except BridgeClientError as exc:
        if exc.code == "session_busy":
            return {"state": "unavailable", "reason": "another_session_active"}
    except (DiscoveryError, OSError):
        pass
    return {"state": "unavailable", "reason": "start_not_confirmed"}


def finish_capture(project: Path, session: Path) -> dict:
    try:
        client = _console_client(project)
        if not _has_ownership_guards(client):
            return {"state": "unavailable", "reason": "ownership_guard_unverified"}
        result = client.post("session/end", {"requiredSessionId": session.name})
        if result.get("ok") is True and (session / CONSOLE).is_file():
            return {"state": "recorded"}
    except (BridgeClientError, DiscoveryError, OSError):
        pass
    return {"state": "unavailable", "reason": "capture_end_unverified"}


def console_status(session: Path, events: Sequence[dict] = ()) -> dict:
    declared = next((row.get("consoleCapture") for row in reversed(events)
                     if isinstance(row.get("consoleCapture"), dict)), None)
    artifact = session / CONSOLE
    available = not artifact.is_symlink() and artifact.is_file()
    if not declared:
        return {"state": "recorded" if available else "unavailable", "available": available}
    if not available and declared.get("state") in ("collecting", "recorded"):
        return {"state": "unavailable", "reason": "console_artifact_missing", "available": False}
    return {**declared, "available": available}
