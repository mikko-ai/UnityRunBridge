import json
import threading
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from unityctl.run_events import RunEvents
from unityctl.watch import create_watch_server, read_events, select_session

PNG = b"\x89PNG\r\n\x1a\nfixture"


def create_session(tmp_path, name="测试-01"):
    for folder in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / folder).mkdir(exist_ok=True)
    session = tmp_path / ".unity-agent" / "sessions" / name
    (session / "artifacts").mkdir(parents=True)
    return session


def test_reads_only_complete_event_rows(tmp_path):
    session = create_session(tmp_path)
    RunEvents(session).emit("run-started", {"status": "running"})
    with (session / "run-events.jsonl").open("a") as stream:
        stream.write('{"truncated":')
    assert len(read_events(session)) == 1
    assert select_session(tmp_path) == session
    assert select_session(tmp_path, "../sessions/测试-01") is None


def test_watch_preview_requires_a_pinned_session(tmp_path):
    with pytest.raises(ValueError, match="session-id"):
        create_watch_server(tmp_path, realtime=True)


def test_watch_preview_is_readonly_rate_limited_and_never_falls_back(tmp_path, monkeypatch):
    from unityctl import watch

    session = create_session(tmp_path, "live-session")
    records = []
    monkeypatch.setattr(watch, "read_bridge_info",
                        lambda _: SimpleNamespace(pid=1, base_url="http://127.0.0.1:18901", token="private-bridge-token"))
    monkeypatch.setattr(watch, "is_pid_alive", lambda _: True)
    monkeypatch.setattr(watch, "_attach_editor", lambda _: {"online": True})

    def fetch(client, name, after, scope):
        records.append((name, after, scope))
        assert client.token == "private-bridge-token"
        if after > 5:
            raise watch.BridgeClientError("stopped", "game_view_not_focused")
        return ("aa" * 16, {"id": 6, "epoch": 4, "width": 1, "height": 1, "ageMs": 9}, b"\x00\xff\x01\xff")

    monkeypatch.setattr(watch, "fetch_preview", fetch)
    server, url = create_watch_server(tmp_path, session_id=session.name, realtime=True)
    listener = threading.Thread(target=server.serve_forever)
    listener.start()
    try:
        with urlopen(url + "state") as response:
            assert json.load(response)["livePreviewEnabled"] is True
        with urlopen(url + "live-frame?after=5") as response:
            assert response.headers["Content-Type"] == "application/octet-stream"
            metadata = json.loads(response.headers["X-Watch-Frame"])
            assert "private-bridge-token" not in str(response.headers)
            assert metadata["id"] == 6 and response.read() == bytes([0, 255, 1, 255])
        with urlopen(url + "live-frame?after=6") as response:
            assert json.load(response)["code"] == "no_new_frame"
        time.sleep(.11)
        with urlopen(url + "live-frame?after=6") as response:
            assert json.load(response)["code"] == "game_view_not_focused"
        assert records == [(session.name, 5, None), (session.name, 6, "aa" * 16)]
        foreign = url.replace(f"session/{session.name}/", "session/another/")
        for request, code in ((Request(foreign + "live-frame"), 404),
                              (Request(url + "live-frame", method="POST"), 501),
                              (Request(url + "live-frame?scope=foreign"), 400)):
            with pytest.raises(HTTPError) as error:
                urlopen(request)
            assert error.value.code == code
    finally:
        server.shutdown()
        listener.join()
        server.server_close()


def test_watch_live_readonly_scoped_endpoints(tmp_path):
    session = create_session(tmp_path)
    frame = session / "artifacts" / "frame.png"
    frame.write_bytes(PNG)
    invalid = session / "artifacts" / "private.png"
    invalid.write_bytes(PNG)
    events = RunEvents(session)
    events.emit("run-started", {"status": "running", "name": "test"})
    server, url = create_watch_server(tmp_path)
    listener = threading.Thread(target=server.serve_forever)
    listener.start()
    try:
        with urlopen(url + "state") as response:
            assert response.headers["Cache-Control"] == "no-store"
            assert json.load(response)["status"] == "running"
        events.emit("step-finished", {"stepIndex": 0, "frame": "frame.png", "status": "passed",
                                      "gestureFrameToken": "a" * 32})
        events.emit("run-finished", {"status": "passed"})
        with urlopen(url + "state") as response:
            state = json.load(response)
        assert len(state["events"]) == 3 and state["status"] == "passed"
        assert "gestureFrameToken" not in state["events"][1]
        name = "%E6%B5%8B%E8%AF%95-01"
        with urlopen(url + f"frame/{name}/frame.png") as response:
            assert response.read() == PNG
        host = f"http://127.0.0.1:{server.server_port}/"
        for request in (
            Request(url + "state", headers={"Host": "bad.example"}),
            Request(host + "state"),
            Request(url + f"frame/{name}/private.png"),
            Request(url + "frame/%2e%2e%2fsessions/private.png"),
        ):
            with pytest.raises(HTTPError) as error:
                urlopen(request)
            assert error.value.code == 404
        with pytest.raises(HTTPError) as error:
            urlopen(Request(url + "state", method="POST"))
        assert error.value.code == 501
    finally:
        server.shutdown()
        listener.join()
        server.server_close()


def test_fixed_watch_never_falls_back_or_serves_another_sessions_frame(tmp_path, monkeypatch):
    from unityctl import watch

    old = create_session(tmp_path, "2026-11-30_073953_old")
    a = RunEvents(old)
    a.emit("run-started", {"kind": "agent"})
    a.emit("step-finished", {"stepIndex": 0, "frame": "same.png"})
    a.emit("run-finished", {"status": "passed"})
    (old / "artifacts" / "same.png").write_bytes(PNG + b"old")
    new = create_session(tmp_path, "2026-11-30_073953_new")
    (new / "session.json").write_text(json.dumps({"sessionId": new.name, "trigger": "agent"}))
    editor = {"online": False, "state": None}
    monkeypatch.setattr(watch, "_attach_editor", lambda project: dict(editor))

    server, project_url = create_watch_server(tmp_path)
    listener = threading.Thread(target=server.serve_forever)
    listener.start()
    try:
        def state(url):
            with urlopen(url + "state") as response:
                return json.load(response)

        new_url = project_url + f"session/{new.name}/"
        old_url = project_url + f"session/{old.name}/"
        assert state(project_url)["scope"] == "project"
        assert state(old_url)["status"] == "passed"
        assert state(new_url) == {
            "sessionId": new.name, "scope": "session", "status": "waiting",
            "events": [], "editor": editor,
        }
        assert state(project_url + "session/nonexistent/")["status"] == "missing"

        b = RunEvents(new)
        b.emit("run-started", {"kind": "agent"})
        editor.update(online=True, state="playing")
        assert state(new_url)["status"] == "running"
        assert state(new_url)["editor"]["online"] is True
        assert state(project_url)["sessionId"] == new.name
        editor.update(online=False, state=None)
        assert state(new_url)["sessionId"] == new.name
        assert state(new_url)["editor"]["online"] is False
        editor.update(online=True, state="playing")
        resumed = state(new_url)
        assert resumed["sessionId"] == new.name and resumed["status"] == "running"
        assert resumed["editor"]["online"] is True and not any(row.get("frame") for row in resumed["events"])
        (new / "artifacts" / "same.png").write_bytes(PNG + b"new")
        b.emit("step-finished", {"stepIndex": 0, "frame": "same.png"})
        b.emit("run-finished", {"status": "failed"})
        assert state(new_url)["status"] == "failed"
        assert state(old_url)["sessionId"] == old.name
        with urlopen(new_url + f"frame/{new.name}/same.png") as response:
            assert response.read() == PNG + b"new"
        for url in (new_url + f"frame/{old.name}/same.png", project_url + "session/%2e%2e/state"):
            with pytest.raises(HTTPError) as error:
                urlopen(url)
            assert error.value.code == 404
    finally:
        server.shutdown()
        listener.join()
        server.server_close()


def test_pinned_server_exposes_only_its_own_session(tmp_path):
    first = create_session(tmp_path, "first")
    other = create_session(tmp_path, "other")
    for session in (first, other):
        RunEvents(session).emit("run-started", {"kind": "agent"})
    server, url = create_watch_server(tmp_path, session_id=first.name)
    listener = threading.Thread(target=server.serve_forever)
    listener.start()
    try:
        assert url.endswith("/session/first/")
        with urlopen(url + "state") as response:
            assert json.load(response)["sessionId"] == first.name
        with pytest.raises(HTTPError) as error:
            urlopen(url.removesuffix("first/") + "other/state")
        assert error.value.code == 404
    finally:
        server.shutdown()
        listener.join()
        server.server_close()
