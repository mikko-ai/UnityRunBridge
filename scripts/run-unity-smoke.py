#!/usr/bin/env python3
"""Repeatable UTF and Game View smoke cases for Unity 2022.3.62f2."""

import argparse
import json
import math
import os
import secrets
import shutil
import signal
import socket
import statistics
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "scripts" / "fixtures" / "smoke"
BRIDGE = ROOT / "packages" / "com.mk.unity-agent-bridge"
FOCUS = "UnityRunBridge.Examples.UiReviewDemo.FocusedControl"
BASELINE_RESET = "UiLocateBaselineReset.Reset"


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def project_at(base, name, dependencies):
    project = base / name
    for directory in ("Assets", "Packages", "ProjectSettings", ".unity-agent"):
        (project / directory).mkdir(parents=True)
    (project / "ProjectSettings/ProjectVersion.txt").write_text(
        "m_EditorVersion: 2022.3.62f2\nm_EditorVersionWithRevision: 2022.3.62f2 (7670c08855a9)\n"
    )
    write_json(project / "Packages/manifest.json", {"dependencies": dependencies})
    return project


def cli(project, *args, expected="ok", timeout=30, save=None, metrics=None):
    started = time.perf_counter_ns()
    result = subprocess.run(
        [sys.executable, "-m", "unityctl.cli", "--project", str(project), *map(str, args)],
        capture_output=True, text=True, timeout=timeout,
    )
    if metrics is not None:
        metrics.append({
            "command": str(args[0]),
            "millis": (time.perf_counter_ns() - started) / 1_000_000,
            "responseBytes": len((result.stdout or result.stderr).encode("utf-8")),
            "exitCode": result.returncode,
        })
    if save:
        (project / save).write_text(result.stdout or result.stderr, encoding="utf-8")
    try:
        data = json.loads(result.stdout or result.stderr)
    except ValueError:
        raise RuntimeError(f"{args}: {result.stdout}\n{result.stderr}") from None
    accepted = (expected,) if isinstance(expected, str) else expected
    if result.returncode == 0:
        assert data.get("ok") is True and "ok" in accepted, (args, data)
    else:
        assert data.get("ok") is False and data.get("code") in accepted, (args, data)
    return data


def run_utf(base, unity, project=None):
    if project is None:
        project = project_at(base, "utf", {"com.unity.test-framework": "1.1.33"})
    for mode in ("Edit", "Play"):
        folder = project / "Assets" / mode
        folder.mkdir()
        definition = {"name": f"BridgeSmoke{mode}", "optionalUnityReferences": ["TestAssemblies"]}
        if mode == "Edit":
            definition["includePlatforms"] = ["Editor"]
        write_json(folder / f"{mode}.asmdef", definition)
        shutil.copyfile(FIXTURES / f"BridgeSmoke{mode}.cs", folder / f"BridgeSmoke{mode}.cs")

    for job, mode, pattern, expected in (
        ("edit-pass", "EditMode", "BridgeSmokeEdit.Passes", "ok"),
        ("play-pass", "PlayMode", "BridgeSmokePlay.RunsInPlayMode", "ok"),
        ("edit-fail", "EditMode", "BridgeSmokeEdit.Fails", "tests_failed"),
    ):
        report = cli(project, "test", "run", "--mode", mode, "--filter", pattern,
                     "--job-id", job, "--unity", unity, "--timeout", 240, timeout=260,
                     expected=expected, save=f"{job}.json")
        observed = cli(project, "test", "status", job, expected=expected)
        assert observed == report, (observed, report)
        assert Path(report["resultsPath"]).is_file() and Path(report["logPath"]).is_file()
        assert report["counts"]["total"] == 1, report
        if expected == "ok":
            assert report["status"] == "passed" and report["counts"]["passed"] == 1, report
        else:
            assert report["counts"]["failed"] == 1, report
            failure, = report["failures"]
            assert failure["name"] == pattern and "Intentional UTF smoke failure" in failure["message"], report
        print(f"{job}: {report['status']} ({report['reportPath']})", flush=True)


def wait_for_editor(project, process, dimensions, *, game_view_marker=True):
    deadline = time.monotonic() + 120
    marker = project / "game-view-ready.txt"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Unity exited before handshake: {process.returncode}")
        if not game_view_marker or marker.is_file():
            message = marker.read_text() if game_view_marker else "ready"
            if message and message != "ready":
                raise RuntimeError(f"Game View {dimensions}: {message}")
            if message == "ready":
                try:
                    result = cli(project, "status", timeout=8)
                    if result["editorState"] == "idle":
                        return
                except (AssertionError, RuntimeError, subprocess.TimeoutExpired):
                    pass
        time.sleep(0.5)
    raise TimeoutError(f"Game View {dimensions} did not become ready")


def capture(project, width, height, name):
    frame = cli(project, "snapshot", "--max-long-edge", "640", "--annotate", save=f"{name}.json")
    assert frame["referenceScreen"] == {"width": width, "height": height}, frame
    assert frame["coordinateSpace"] == "image-top-left", frame
    assert (frame["width"], frame["height"]) == (width // 2, height // 2), frame
    with Path(frame["path"]).open("rb") as stream:
        png = stream.read(24)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR", frame
    assert struct.unpack(">II", png[16:24]) == (frame["width"], frame["height"]), frame
    return frame


def click(project, frame, x, y, *, expected="ok", adjust_width=0, metrics=None):
    reference = frame["referenceScreen"]
    return cli(project, "click-at", "--x", x, "--y", y, "--image-width", frame["width"],
               "--image-height", frame["height"], "--reference-width", reference["width"] + adjust_width,
               "--reference-height", reference["height"], expected=expected, metrics=metrics)


def verify_delivery_setup(project, unity, upm):
    package_id = "com.mk.unity-agent-bridge"
    manifest = project / "Packages/manifest.json"
    original = manifest.read_bytes()
    first = cli(project, "init", "--yes", "--unity", unity, "--unity-version", "2022.3.62f2",
                save="delivery-init-default.json")
    assert first["packageAction"] == "skipped" and not first["packageInstalled"], first
    assert manifest.read_bytes() == original
    assert "unityctl init --install-package" in first["nextSteps"][0], first
    no_bridge = cli(project, "status", expected="bridge_unreachable", save="delivery-before-editor.json")
    assert "unityctl start" in no_bridge["message"], no_bridge

    reference = f"file:{upm}"
    installed = cli(project, "init", "--yes", "--install-package", "--package-ref", reference,
                    save="delivery-init-install.json")
    assert installed["packageAction"] == "installed" and installed["packageRef"] == reference, installed
    assert json.loads(manifest.read_text())["dependencies"][package_id] == reference
    config = project / ".unity-agent/config.json"
    local = project / ".unity-agent/config.local.json"
    snapshots = [item.read_bytes() for item in (manifest, config, local)]
    repeat = cli(project, "init", "--yes", "--install-package", "--package-ref", "file:/unused.tgz",
                 save="delivery-init-repeat.json")
    assert repeat["packageAction"] == "already_installed", repeat
    assert [item.read_bytes() for item in (manifest, config, local)] == snapshots
    ignore = (project / ".unity-agent/.gitignore").read_text().splitlines()
    assert {"config.local.json", "bridge.json", "sessions/", "test-runs/", "visual-runs/"} <= set(ignore)
    cli(project, "config", "validate", save="delivery-config.json")
    cli(project, "skills", "init", save="delivery-skills.json")
    assert (project / ".agents/skills/unityctl/SKILL.md").is_file()


def verify_realtime_package_doctor(base, unity, upm, expectation, *, reload=False):
    project = project_at(base, "package-doctor", {
        "com.mk.unity-agent-bridge": f"file:{upm}", "com.unity.inputsystem": "1.7.0",
    })
    (project / "ProjectSettings/ProjectSettings.asset").write_text(
        "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!129 &1\n"
        "PlayerSettings:\n  serializedVersion: 26\n  productName: DeliveryFixture\n  activeInputHandler: 2\n"
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        write_json(project / ".unity-agent/config.json", {
            "version": 1, "bridge": {"preferredPort": probe.getsockname()[1]},
            "capture": {"realtime": {"enabled": True},
                        "screenshot": {"enabled": True, "allowAgentRequest": True, "agentImageAccess": "allow"}},
        })
    write_json(project / ".unity-agent/config.local.json", {"unityExecutablePath": str(unity)})
    if reload:
        folder = project / "Assets/Editor"
        folder.mkdir()
        shutil.copyfile(FIXTURES / "PrepareHeadlessReload.cs", folder / "PrepareHeadlessReload.cs")
    editor = subprocess.Popen([str(unity), "-batchmode", "-nographics", "-projectPath", str(project),
                               "-logFile", str(project / "editor.log")],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_editor(project, editor, "package-doctor", game_view_marker=False)
        pack = json.loads((project / "Packages/packages-lock.json").read_text())["dependencies"]
        assert pack["com.mk.unity-agent-bridge"]["source"] == "local-tarball", pack
        present = expectation == "available"
        expected = "vision_not_ready" if present else "bridge_capability_missing"
        realtime = cli(project, "doctor", "--realtime-vision", expected=expected, save="package-doctor.json")
        assert realtime["versions"]["loadedBridgeVersion"], realtime
        states = {item["state"] for item in realtime["requirements"]}
        if present:
            assert states == {"available"} and realtime["realtimeVision"]["ready"] is False, realtime
            assert "input-system" in realtime["realtimeVision"]["continuousBackends"], realtime
        else:
            assert states == {"missing"} and realtime["realtimeVision"] is None, realtime
        print(f"Package Bridge {expectation}: {expected}", flush=True)
        if reload:
            verify_headless_domain_reload(project, editor)
    finally:
        terminate(editor)


def verify_headless_domain_reload(project, editor):
    from unityctl.client import BridgeClient, BridgeClientError
    from unityctl.discovery import read_bridge_info
    from unityctl.realtime_vision import VisionStream

    def marker(name, seconds=35):
        file = project / name
        until = time.monotonic() + seconds
        while time.monotonic() < until and editor.poll() is None:
            if file.is_file():
                value = file.read_text()
                if value:
                    return value
            time.sleep(.05)
        raise AssertionError(f"missing reload marker: {name}, editor exit: {editor.poll()}")

    def assert_no_stream(client, unissued_lease):
        readiness = client.get("vision/v1/status")
        assert readiness["streamActive"] is False and readiness["ready"] is False, readiness
        with_stream = VisionStream(client)
        with_stream.lease = unissued_lease
        try:
            with_stream.latest()
        except BridgeClientError as exc:
            assert exc.code == "vision_stream_closed", exc.code
        else:
            raise AssertionError("an unissued stream was not rejected")
        finally:
            with_stream.connection.close()

    original_domain = marker("package-reload-ready.txt")
    original = read_bridge_info(project)
    assert original.pid == editor.pid, "wrong Unity instance before reload"
    client = BridgeClient(original.base_url, original.token)
    session_id = "headless-reload-" + secrets.token_hex(6)
    session = project / ".unity-agent" / "sessions" / session_id
    session.mkdir(parents=True)
    client.start_session(session_id, str(session))
    unissued = secrets.token_hex(16)
    assert_no_stream(client, unissued)
    started = time.monotonic()
    (project / "package-reload.pending").touch()
    (project / "package-reload.pending").replace(project / "package-reload.request")
    before = marker("package-reload-before.txt")
    after = marker("package-reload-after.txt")
    assert original_domain == before and before != after, (original_domain, before, after)
    wait_for_editor(project, editor, "after package domain reload", game_view_marker=False)
    restored = read_bridge_info(project)
    assert restored.pid == editor.pid and restored.pid == original.pid, "Unity was restarted, not reloaded"
    client = BridgeClient(restored.base_url, restored.token)
    status = client.get_status()
    assert status["editorState"] == "idle", status
    assert status["hasActiveSession"] is True and status["sessionId"] == session_id, status
    diagnostic = cli(project, "doctor", "--realtime-vision", expected="vision_not_ready", save="package-doctor-after-reload.json")
    assert {item["state"] for item in diagnostic["requirements"]} == {"available"}, diagnostic
    assert_no_stream(client, unissued)
    client.post("session/end", {"requiredSessionId": session_id})
    assert client.get_status()["hasActiveSession"] is False
    write_json(project / "package-reload-report.json", {
        "mode": "batch-edit-mode", "unityVersion": restored.unity_version, "unityPid": restored.pid,
        "domainBefore": before, "domainAfter": after, "wallMs": (time.monotonic() - started) * 1000,
        "bridgeRecovered": True, "sessionRestored": True, "sessionEnded": True,
        "projectTokenRetained": original.token == restored.token,
        "unissuedStreamRejectedBeforeAndAfter": True, "actualLiveStreamInvalidationVerified": False,
    })
    print("Edit Mode reload: new domain, same Editor, Bridge and tracked session recovered; no live stream asserted", flush=True)


def run_visual(base, unity, width, height, *, watch=False, model=False, records=False, upm=None, locate_baseline=False):
    dimensions = f"{width}x{height}"
    project = project_at(base, dimensions, {
        **({"com.mk.unity-agent-bridge": f"file:{BRIDGE}"} if upm is None else {}),
        "com.unity.ugui": "1.0.0",
        **({"com.unity.test-framework": "1.1.33"} if records else {}),
    })
    if upm is not None:
        verify_delivery_setup(project, unity, upm)
    (project / "Assets/Editor").mkdir()
    (project / "Assets/Scenes").mkdir()
    (project / "game-view-size.txt").write_text(dimensions)
    shutil.copyfile(FIXTURES / "PrepareGameView.cs", project / "Assets/Editor/PrepareGameView.cs")
    shutil.copyfile(ROOT / "examples/verification/ui/UiReviewDemo.cs", project / "Assets/UiReviewDemo.cs")
    config = project / ".unity-agent/config.json"
    demo_settings = {
        "gameplay": {"enabled": True, "whitelist": [FOCUS]},
        "capture": {"screenshot": {"enabled": True, "allowAgentRequest": True, "agentImageAccess": "allow"}},
    }
    # The synthetic Editor must not compete for the user's active project's Bridge port.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        fixture_bridge = {"preferredPort": probe.getsockname()[1]}
    if locate_baseline:
        shutil.copyfile(FIXTURES / "UiLocateBaselineReset.cs", project / "Assets/UiLocateBaselineReset.cs")
        demo_settings["gameplay"]["whitelist"].append(BASELINE_RESET)
    if upm is None:
        write_json(config, {**demo_settings, "bridge": fixture_bridge})
    else:
        write_json(config, {**json.loads(config.read_text()), "bridge": fixture_bridge})
    editor = subprocess.Popen([str(unity), "-projectPath", str(project), "-logFile", str(project / "editor.log"), "-executeMethod", "PrepareGameView.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_editor(project, editor, dimensions)
        if upm is not None:
            package = json.loads((project / "Packages/packages-lock.json").read_text())["dependencies"]["com.mk.unity-agent-bridge"]
            assert package["source"] == "local-tarball", package
            start = cli(project, "start", save="delivery-editor-reuse.json")
            assert start["pid"] == editor.pid and start["code"] == "already_running", start
            cli(project, "doctor", save="delivery-doctor.json")
            cli(project, "snapshot", expected="capture_requires_play_mode", save="delivery-capture-in-edit.json")
            cli(project, "play", "--session", "delivery-defaults")
            cli(project, "gameplay", "invoke", FOCUS, expected="gameplay_disabled", save="delivery-gameplay-default.json")
            cli(project, "stop", "--latest")
            current = json.loads(config.read_text())
            write_json(config, {**current, **demo_settings})
        if watch:
            verify_watch(project)
            return
        if model:
            verify_live_model(project)
            return
        if records:
            verify_watch(project)
            verify_agent_watch(project)
            verify_offline_record(project)
            return project
        if locate_baseline:
            return run_locate_baseline(project, width, height)
        cli(project, "play", "--session", "coordinate-smoke")
        before = capture(project, width, height, "before")
        x, y = before["width"] / 2, before["height"] / 2
        click(project, before, x, y, adjust_width=1, expected="game_view_resized")
        assert cli(project, "gameplay", "invoke", FOCUS)["result"] == "launcher"
        assert click(project, before, x, y)["clicked"] == "ReviewCanvas/Open"
        opened = capture(project, width, height, "opened")
        click(project, opened, x, y, expected="no_click_handler")
        assert cli(project, "gameplay", "invoke", FOCUS)["result"] == "confirm"
        sidecar = json.loads(Path(opened["annotationsPath"]).read_text())
        cancel = next(item for item in sidecar["elements"] if item["path"] == "ReviewCanvas/Dialog/Card/Cancel")
        assert click(project, opened, cancel["screenX"], cancel["screenY"])["clicked"] == cancel["path"]
        assert cli(project, "gameplay", "invoke", FOCUS)["result"] == "launcher"
        capture(project, width, height, "closed")
        cli(project, "stop", "--latest", save="stop.json")
        print(f"{dimensions}: coordinate clicks, stale size and blocking overlay verified", flush=True)
    finally:
        terminate(editor)


def run_locate_baseline(project, width, height):
    """Compare operation sequences on the same ready screen, not simulated model time."""
    opened = "ReviewCanvas/Open"
    refused = ("ok", "no_click_handler", "game_view_resized", "occluded", "not_interactable")
    play = []
    stop = []
    warmups = []
    samples = []
    strategies = ("image", "hierarchy", "known-path")

    def execute(strategy):
        metrics = []
        artifact_bytes = 0
        failure = None
        result = {}
        if strategy == "image":
            frame = cli(project, "snapshot", "--max-long-edge", 640, metrics=metrics)
            assert frame["referenceScreen"] == {"width": width, "height": height}, frame
            artifact_bytes = Path(frame["path"]).stat().st_size
            x, y = frame["width"] // 2, frame["height"] // 2
            hit = cli(project, "hit-test", "--x", x, "--y", y, "--image-width", frame["width"],
                      "--image-height", frame["height"], metrics=metrics)
            hits = hit["ugui"]["hits"]
            if not hits or not (hits[0]["path"] == opened or hits[0]["path"].startswith(opened + "/")):
                failure = {"stage": "hit-test", "code": "unexpected_hit", "top": hits[0] if hits else None}
            else:
                result = click(project, frame, x, y, metrics=metrics,
                               expected=refused)
                if not result["ok"]:
                    failure = {"stage": "click-at", "code": result["code"], "hit": hits[0]}
        elif strategy == "hierarchy":
            found = cli(project, "hierarchy", "find", "--name", "Open", "--under", "ReviewCanvas",
                        "--component", "Button", "--active-only", metrics=metrics)
            assert not found["truncated"] and found["matchedCount"] == 1, found
            path = found["nodes"][0]["path"]
            assert path == opened, found
            result = cli(project, "click", path, metrics=metrics, expected=refused)
        else:
            result = cli(project, "click", opened, metrics=metrics, expected=refused)
        if failure is None and not result["ok"]:
            failure = {"stage": "click", "code": result["code"]}
        # On a refusal the postcondition must prove no modal opened. Never retry
        # an issued click in the same sample. Positive samples explicitly reset.
        verification = []
        observed = cli(project, "gameplay", "invoke", FOCUS, metrics=verification)["result"]
        if failure is None:
            assert result["clicked"] == opened and observed == "confirm", (result, observed)
            assert cli(project, "gameplay", "invoke", BASELINE_RESET,
                       metrics=verification)["result"] == "launcher"
        else:
            assert observed == "launcher", (failure, observed)
        return {
            "strategy": strategy, "expectedTarget": opened, "actualTarget": result.get("clicked"),
            "failure": failure,
            "cliMillis": sum(entry["millis"] for entry in metrics),
            "responseBytes": sum(entry["responseBytes"] for entry in metrics),
            "artifactBytes": artifact_bytes, "calls": len(metrics), "commands": metrics, "verifyAndReset": verification,
        }

    cli(project, "play", "--session", "ui-locate-baseline", metrics=play)
    try:
        assert cli(project, "gameplay", "invoke", FOCUS)["result"] == "launcher"
        for strategy in strategies:
            warmups.append(execute(strategy))
        for index in range(20):
            order = strategies[index % len(strategies):] + strategies[:index % len(strategies)]
            samples.extend(execute(s) for s in order)
        for _ in range(20):
            unsettled = [strategy for strategy in strategies
                         if sum(s["strategy"] == strategy and s["failure"] is None for s in samples) < 20]
            if not unsettled:
                break
            samples.extend(execute(strategy) for strategy in unsettled)
    finally:
        cli(project, "stop", "--latest", metrics=stop)
    summary = {}
    for strategy in strategies:
        selected = [x for x in samples if x["strategy"] == strategy]
        successful = [row for row in selected if row["failure"] is None]
        times = sorted(row["cliMillis"] for row in successful)
        n = len(times)
        summary[strategy] = {
            "n": n, "attempts": len(selected), "failed": len(selected) - n,
            "p50Millis": (times[(n - 1) // 2] + times[n // 2]) / 2 if n else None,
            "p95Millis": times[math.ceil(.95 * n) - 1] if n else None,
            "callsPerSuccess": successful[0]["calls"] if n else None,
        }
    write_json(project / "ui-locate-baseline.json", {
        "layout": {"width": width, "height": height},
        "play": play, "stop": stop, "warmups": warmups, "samples": samples, "summary": summary,
    })
    print(f"{width}x{height} baseline: {json.dumps(summary)}", flush=True)
    return all(group["n"] >= 20 for group in summary.values())


def run_ui_index(base, unity, upm=None, expected_legacy=False):
    project = project_at(base, "ui-index", {
        "com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}", "com.unity.ugui": "1.0.0",
    })
    config = project / ".unity-agent/config.json"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        write_json(config, {"version": 1, "bridge": {"preferredPort": probe.getsockname()[1]}})
    write_json(project / ".unity-agent/config.local.json", {"unityExecutablePath": str(unity)})
    folder = project / "Assets/Editor"
    folder.mkdir()
    shutil.copyfile(FIXTURES / "PrepareUiIndex.cs", folder / "PrepareUiIndex.cs")
    editor = subprocess.Popen([str(unity), "-batchmode", "-nographics", "-projectPath", str(project),
                               "-logFile", str(project / "editor.log"), "-executeMethod", "PrepareUiIndex.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_editor(project, editor, "UI index fixture")
        if upm:
            lock = json.loads((project / "Packages/packages-lock.json").read_text())
            assert lock["dependencies"]["com.mk.unity-agent-bridge"]["source"] == "local-tarball"
        if expected_legacy:
            assert cli(project, "status")["bridgeVersion"].startswith("0.4.")
            cli(project, "ui-index", "sync", expected="bridge_capability_missing", save="legacy-index-sync.json")
            cli(project, "ui-index", "click", "--scene", "Assets/Scenes/Unused.unity",
                "--runtime-token", "0" * 32, expected="bridge_capability_missing", save="legacy-index-click.json")
            assert not (project / "Library/UnityRunBridge/ui-index.sqlite3").exists()
            print("Legacy Unity Bridge: scan/click refused without fallback", flush=True)
            return
        files = [project / name for name in (
            "Assets/Menu/Menu.prefab", "Assets/Menu/Menu.prefab.meta",
            "Packages/manifest.json", "Packages/packages-lock.json", "ProjectSettings/ProjectVersion.txt",
        )]
        before = [path.read_bytes() for path in files]
        cli(project, "skills", "init")
        doctor = cli(project, "doctor", "--require-route", "POST", "ui-index/scan", save="ui-index-doctor.json")
        assert doctor["versions"]["loadedBridgeVersion"] == "0.6.0", doctor
        cold = cli(project, "ui-index", "sync", "--root", "Assets/Menu", save="ui-index-cold.json")
        assert cold["scanned"] == cold["controlsScanned"] == 1, cold
        warm = cli(project, "ui-index", "sync", "--root", "Assets/Menu", save="ui-index-warm.json")
        assert warm["scanned"] == 0 and warm["unchanged"] == 1, warm
        item, = cli(project, "ui-index", "find", "--root", "Assets/Menu", "Open Test",
                    "--type", "Button", save="ui-index-found.json")["controls"]
        assert item["assetPath"] == "Assets/Menu/Menu.prefab" and int(item["localFileId"]) != 0, item
        cli(project, "ui-index", "annotate", "--root", "Assets/Menu", item["id"],
            "--alias", "open-demo", "--purpose", "测试夹具入口", "--origin", "source-inference",
            "--evidence", "PrepareUiIndex.Setup")
        notes = (project / ".unity-agent/ui-index-annotations.sqlite3").read_bytes()
        assert cli(project, "ui-index", "sync", "--root", "Assets/Menu", "--full")["scanned"] == 1
        assert (project / ".unity-agent/ui-index-annotations.sqlite3").read_bytes() == notes
        result_files = project / "Library/UnityRunBridge/ui-index-results"
        assert not list(result_files.glob("*.jsonl")), result_files
        assert [path.read_bytes() for path in files] == before
    finally:
        terminate(editor)

    found = cli(project, "ui-index", "find", "--root", "Assets/Menu", "--alias", "OPEN-DEMO",
                save="ui-index-offline.json")
    saved, = found["controls"]
    assert saved["id"] == item["id"] and not found["liveVerified"] and not saved["annotation"]["stale"], found
    print(f"UI index: cold/warm/full, offline alias and read-only asset files verified ({project})", flush=True)


def run_indexed_click(base, unity, upm=None, *, layout=(640, 360), benchmark=False):
    project = project_at(base, "ui-index-click", {
        "com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}", "com.unity.ugui": "1.0.0",
    })
    (project / "Assets/Editor").mkdir()
    (project / "Assets/Scenes").mkdir()
    for name in ("PrepareGameView.cs", "PrepareUiIndexRuntime.cs"):
        shutil.copyfile(FIXTURES / name, project / "Assets/Editor" / name)
    shutil.copyfile(FIXTURES / "UiIndexFixtureProbe.cs", project / "Assets/UiIndexFixtureProbe.cs")
    shutil.copyfile(ROOT / "examples/verification/ui/UiReviewDemo.cs", project / "Assets/UiReviewDemo.cs")
    width, height = layout
    dimensions = f"{width}x{height}"
    (project / "game-view-size.txt").write_text(dimensions)
    probe_name = "UiIndexFixtureProbe.Control"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        write_json(project / ".unity-agent/config.json", {
            "version": 1, "bridge": {"preferredPort": probe.getsockname()[1]},
            "gameplay": {"enabled": True, "whitelist": [probe_name]},
        })
    editor = subprocess.Popen([str(unity), "-projectPath", str(project), "-logFile", str(project / "editor.log"),
                               "-executeMethod", "PrepareUiIndexRuntime.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    scene = "Assets/Scenes/Indexed.unity"
    try:
        wait_for_editor(project, editor, f"indexed-click {dimensions}")
        checked = cli(project, "ui-index", "sync", "--root", "Assets/Menu")
        assert checked["prefabs"] == 1 and checked["controlsScanned"] == 2, checked
        both = cli(project, "ui-index", "find", "--root", "Assets/Menu", "Action")
        assert both["ambiguous"], both
        target, = [item for item in both["controls"] if item["path"][0]["siblingIndex"] == 0]
        target_args = (target["id"], "--root", "Assets/Menu")
        scope = ("--instance-root", "UiCanvas/Panel", "--scene", scene)
        write_json(project / "ui-index-click-target.json", target)

        bound = cli(project, "ui-index", "bind", *target_args, *scope, save="indexed-bound.json")
        assert bound["bound"] and not bound["liveVerified"], bound
        # The target is a real scene-linked prefab instance, not a name-only lookalike.
        started = cli(project, "play", "--scene", scene, "--session", "indexed-click")
        session = Path(started["sessionPath"])
        expected = []
        responses = []
        def probe(action):
            return cli(project, "gameplay", "invoke", probe_name,
                       "--args", json.dumps({"action": action}))["result"]
        if benchmark:
            try:
                return benchmark_indexed(project, layout, probe, target_args, scope)
            finally:
                cli(project, "stop", "--latest")
        def attempt(args, code="ok"):
            result = cli(project, "ui-index", "click", *args, expected=code)
            expected.append(code)
            responses.append(result)
            return result
        try:
            identified = cli(project, "ui-index", "resolve", *target_args, *scope)
            assert identified["resolvedPath"] == "UiCanvas/Panel/Action[0]", identified
            assert identified["liveVerified"] and not identified["clickabilityVerified"], identified
            assert probe("counts") == "0:0"
            actual = attempt((*target_args, *scope))
            assert actual["clicked"] == identified["resolvedPath"] and not actual["forced"], actual
            assert "pointerClick" in actual["events"] and actual["screenPoint"]["width"] > 0, actual
            assert probe("counts") == "1:0"

            for change, code in (
                ("clone", "ui_index_ambiguous"), ("rename", "ui_index_stale"),
                ("reorder", "ui_index_source_mismatch"), ("cover", "occluded"),
                ("disabled", "not_interactable"), ("inactive", "ui_index_handler_mismatch"),
            ):
                probe(change)
                attempt((*target_args, *scope), code)
                assert probe("counts") == "1:0", change
                probe("remove-clone" if change == "clone" else "restore")
            probe("replace-root")
            attempt((*target_args, *scope), "ui_index_source_mismatch")
            assert probe("counts") == "1:0"
            probe("restore-root")
            probe("no-source")
            attempt((*target_args, "--instance-root", "UiCanvas/RuntimeClone", "--scene", scene),
                    "ui_index_source_mismatch")
            assert probe("counts") == "1:0"
            probe("remove-clone")
            attempt((*target_args, "--instance-root", "UiCanvas/Panel", "--scene", "Assets/Scenes/Other.unity"),
                    "ui_index_scene_missing")
            probe("multiple-prefab-handlers")
            multi = attempt((*target_args, *scope))
            assert multi["clickHandlerTypes"] == ["UnityEngine.UI.Button", "UnityEngine.EventSystems.EventTrigger"], multi
            assert probe("counts") == "2:0" and probe("extra-count") == "1"
            with sqlite3.connect(project / "Library/UnityRunBridge/ui-index.sqlite3") as conn:
                conn.execute("UPDATE prefabs SET fingerprint=?", ("0" * 32,))
            attempt((*target_args, *scope), "ui_index_stale")
            assert probe("counts") == "2:0"

            found = cli(project, "hierarchy", "find", "--name", "Dynamic", "--active-only")
            dynamic, = found["nodes"]
            witness = cli(project, "ui-index", "resolve", "--scene", scene, "--runtime-path", dynamic["path"],
                          f"--instance-id={dynamic['instanceId']}")
            dynamic_args = ("--scene", scene, "--runtime-token", witness["runtimeToken"])
            assert attempt(dynamic_args)["clicked"] == "UiCanvas/Dynamic"
            attempt(dynamic_args, "ui_index_witness_expired")
            assert probe("counts") == "3:0"
            persistent = "DontDestroyOnLoad"
            runtime_args = ("--runtime-path", dynamic["path"], f"--instance-id={dynamic['instanceId']}")
            probe("persist-canvas")
            cli(project, "ui-index", "resolve", "--scene", scene, *runtime_args, expected="ui_index_stale")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            assert proof["scene"] == persistent and proof["instanceId"] == dynamic["instanceId"], proof
            attempt(("--scene", scene, "--runtime-token", proof["runtimeToken"]), "ui_index_stale")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            proof_args = ("--scene", persistent, "--runtime-token", proof["runtimeToken"])
            assert attempt(proof_args)["clicked"] == dynamic["path"]
            attempt(proof_args, "ui_index_witness_expired")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            probe("multiple-handlers")
            attempt(("--scene", persistent, "--runtime-token", proof["runtimeToken"]), "ui_index_stale")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            multi = attempt(("--scene", persistent, "--runtime-token", proof["runtimeToken"]))
            assert multi["clickHandlerTypes"] == proof["clickHandlerTypes"] == [
                "UnityEngine.UI.Button", "UnityEngine.EventSystems.EventTrigger"]
            assert probe("counts") == "5:0" and probe("extra-count") == "2"
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            probe("replace-extra-handler")
            refreshed = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            assert refreshed["clickHandlerTypes"] == proof["clickHandlerTypes"]
            attempt(("--scene", persistent, "--runtime-token", proof["runtimeToken"]), "ui_index_stale")
            assert probe("counts") == "5:0" and probe("extra-count") == "2"
            probe("mutate-on-enter")
            interrupted = attempt(("--scene", persistent, "--runtime-token", refreshed["runtimeToken"]), "click_not_dispatched")
            assert "pointerEnter" in interrupted["events"] and "pointerDown" not in interrupted["events"], interrupted
            assert "pointerClick" not in interrupted["events"], interrupted
            assert probe("counts") == "5:0" and probe("extra-count") == "2"
            probe("cover-on-down")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            covered = attempt(("--scene", persistent, "--runtime-token", proof["runtimeToken"]), "click_not_dispatched")
            assert "pointerDown" in covered["events"] and "pointerClick" not in covered["events"], covered
            assert "clicked" not in covered, covered
            assert probe("counts") == "5:0" and probe("extra-count") == "2"
            probe("clear-down-cover")
            proof = cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args)
            probe("restore-canvas")
            attempt(("--scene", persistent, "--runtime-token", proof["runtimeToken"]), "ui_index_stale")
            cli(project, "ui-index", "resolve", "--scene", persistent, *runtime_args, expected="ui_index_stale")
            assert probe("counts") == "5:0"
            witness = cli(project, "ui-index", "resolve", "--scene", scene, "--runtime-path", dynamic["path"],
                          f"--instance-id={dynamic['instanceId']}")
            probe("rename-dynamic")
            attempt(("--scene", scene, "--runtime-token", witness["runtimeToken"]), "ui_index_stale")
            assert probe("counts") == "5:0"
            refound = cli(project, "hierarchy", "find", "--name", "DynamicChanged", "--active-only")
            new_node, = refound["nodes"]
            witness = cli(project, "ui-index", "resolve", "--scene", scene, "--runtime-path", new_node["path"],
                          f"--instance-id={new_node['instanceId']}")
            probe("switch-scene")
            assert cli(project, "status")["activeScenePath"] == "Assets/Scenes/Other.unity"
            attempt(("--scene", scene, "--runtime-token", witness["runtimeToken"]), "ui_index_scene_missing")
        finally:
            cli(project, "stop", "--latest")
        audits = [json.loads(line) for line in (session / "artifacts/interaction-actions.jsonl").read_text().splitlines()]
        audits = [entry for entry in audits if entry.get("action") == "ui-index-click"]
        assert [entry["code"] for entry in audits] == expected, audits
        assert all("runtimeToken" not in entry["request"] for entry in audits), audits
        for audit, response in zip(audits, responses):
            if response.get("code") == "click_not_dispatched":
                assert audit["events"] == response["events"] and "clicked" not in audit, (audit, response)
        assert sum(entry["ok"] for entry in audits) == 5
        write_json(project / "indexed-click-result.json", {"methods": expected, "responses": responses, "audits": audits,
                                                          "expectedCallbacks": 7, "unexpectedCallbacks": 0})
        print(f"Indexed click: {len(expected)} attempts; 7 intended callbacks, 0 unexpected ({project})", flush=True)
    finally:
        terminate(editor)


def run_indexed_viewport(base, unity, upm=None, baseline=False):
    project = project_at(base, "indexed-viewport", {
        "com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}", "com.unity.ugui": "1.0.0",
    })
    for folder in ("Assets/Editor", "Assets/Scenes"):
        (project / folder).mkdir()
    for name in ("PrepareGameView.cs", "PrepareIndexedViewport.cs"):
        shutil.copyfile(FIXTURES / name, project / "Assets/Editor" / name)
    shutil.copyfile(FIXTURES / "IndexedViewportProbe.cs", project / "Assets/IndexedViewportProbe.cs")
    shutil.copyfile(ROOT / "examples/verification/ui/UiReviewDemo.cs", project / "Assets/UiReviewDemo.cs")
    (project / "game-view-size.txt").write_text("1080x1920")
    probe_name = "IndexedViewportProbe.Control"
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        write_json(project / ".unity-agent/config.json", {
            "version": 1, "bridge": {"preferredPort": port.getsockname()[1]},
            "gameplay": {"enabled": True, "whitelist": [probe_name]},
        })
    write_json(project / ".unity-agent/config.local.json", {"unityExecutablePath": str(unity)})
    scene = "Assets/Scenes/Viewport.unity"
    editor = subprocess.Popen([str(unity), "-projectPath", str(project), "-logFile", str(project / "editor.log"),
                               "-executeMethod", "PrepareIndexedViewport.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_editor(project, editor, "indexed viewport")
        doctor = cli(project, "doctor", "--require-capability", "ui-index", save="doctor.json")
        if upm:
            versions = doctor["versions"]
            assert versions["declaredUpmReference"] == f"file:{upm}"
            assert versions["loadedBridgeVersion"] == versions["cliVersion"]
        play = cli(project, "play", "--scene", scene, "--session", "indexed-viewport")

        def attempt(name, code, label):
            found, = cli(project, "hierarchy", "find", "--name", name, "--active-only")["nodes"]
            proof = cli(project, "ui-index", "resolve", "--scene", scene, "--runtime-path", found["path"],
                        f"--instance-id={found['instanceId']}")
            return cli(project, "ui-index", "click", "--scene", scene, "--runtime-token", proof["runtimeToken"],
                       expected=code, save=f"{label}.json")

        def probe(action):
            return cli(project, "gameplay", "invoke", probe_name, "--args",
                       json.dumps({"action": action}))["result"]

        try:
            frame = cli(project, "snapshot", "--max-long-edge", "640", save="frame.json")
            assert frame["referenceScreen"] == {"width": 1080, "height": 1920}, frame
            inspected = cli(project, "hierarchy", "inspect", "Canvas/Target")["node"]
            rect = inspected["screenRect"]
            x, y = rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2
            observed = cli(project, "hit-test", "--x", x * frame["width"] / 1080,
                           "--y", (1 - y / 1920) * frame["height"],
                           "--image-width", frame["width"], "--image-height", frame["height"],
                           save="hit-test.json")
            assert observed["ugui"]["hits"][0]["path"] == "Canvas/Target/Art", observed
            editor_screen = probe("counts")
            write_json(project / "dimensions.json", {"editorScreen": editor_screen, "buttonCenter": [x, y]})
            expected_codes = ["ui_index_offscreen"] if baseline else [
                "ok", "ui_index_offscreen", "occluded", "no_click_handler",
            ]
            result = attempt("Target", expected_codes[0], "target")
            if baseline:
                assert probe("counts").startswith("0:"), result
            else:
                assert result["clicked"] == "Canvas/Target" and result["raycastHit"] == "Canvas/Target/Art"
                assert result["screenPoint"]["width"] == 1080 and result["screenPoint"]["height"] == 1920, result
                assert result["forced"] is False and "pointerClick" in result["events"], result
                attempt("Offscreen", expected_codes[1], "offscreen")
                probe("cover")
                attempt("Target", expected_codes[2], "occluded")
                probe("wrong-handler")
                attempt("Target", expected_codes[3], "wrong-handler")
                assert probe("counts").startswith("1:"), "Only the initial target may receive pointerClick"
        finally:
            cli(project, "stop", "--latest")
        audit_file = Path(play["sessionPath"]) / "artifacts" / "interaction-actions.jsonl"
        audits = [json.loads(line) for line in audit_file.read_text().splitlines()]
        assert [row["code"] for row in audits] == expected_codes, audits
        print(f"Indexed viewport: {editor_screen}; {expected_codes} ({project})", flush=True)
    finally:
        terminate(editor)


def benchmark_indexed(project, layout, probe, target_args, scope):
    """Measure the same target/callback with each strategy on the same Editor."""
    width, height = layout
    expected = "UiCanvas/Panel/Action[0]"
    refused = ("ok", "no_click_handler", "occluded", "not_interactable", "game_view_resized",
               "ui_index_offscreen", "ui_index_handler_mismatch")
    strategies = ("image", "hierarchy", "known-path", "indexed")
    passed = dict.fromkeys(strategies, 0)
    attempts = dict.fromkeys(strategies, 0)
    samples = []
    total_clicks = 0
    assert probe("counts") == "0:0"

    def execute(strategy):
        nonlocal total_clicks
        metrics = []
        artifact_bytes = 0
        if strategy == "image":
            frame = cli(project, "snapshot", "--max-long-edge", 640, metrics=metrics)
            reference = frame["referenceScreen"]
            assert (reference["width"], reference["height"]) == layout, frame
            x = (width / 2 - 80) * frame["width"] / width
            y = frame["height"] / 2
            artifact_bytes = Path(frame["path"]).stat().st_size
            observed = cli(project, "hit-test", "--x", x, "--y", y, "--image-width", frame["width"],
                           "--image-height", frame["height"], metrics=metrics)["ugui"]["hits"]
            if not observed or observed[0]["path"] != expected:
                result = {"ok": False, "code": "unexpected_hit"}
            else:
                result = click(project, frame, x, y, expected=refused, metrics=metrics)
        elif strategy == "hierarchy":
            found = cli(project, "hierarchy", "find", "--name", "Action", "--under", "UiCanvas/Panel",
                        "--component", "Button", "--active-only", metrics=metrics)
            selected, = [item for item in found["nodes"] if item["path"] == expected]
            result = cli(project, "click", selected["path"], expected=refused, metrics=metrics)
        elif strategy == "known-path":
            result = cli(project, "click", expected, expected=refused, metrics=metrics)
        else:
            result = cli(project, "ui-index", "click", *target_args, *scope, expected=refused, metrics=metrics)
        if result["ok"]:
            assert result["clicked"] == expected, (strategy, result)
            total_clicks += 1
        assert probe("counts") == f"{total_clicks}:0", (strategy, result)
        return {"strategy": strategy, "ok": result["ok"], "code": result.get("code", "ok"),
                "commands": metrics, "cliMillis": sum(row["millis"] for row in metrics),
                "calls": len(metrics), "responseBytes": sum(row["responseBytes"] for row in metrics),
                "artifactBytes": artifact_bytes}

    warmups = [execute(strategy) for strategy in strategies]
    for index in range(40):
        order = strategies[index % len(strategies):] + strategies[:index % len(strategies)]
        for strategy in order:
            if passed[strategy] >= 20:
                continue
            item = execute(strategy)
            samples.append(item)
            attempts[strategy] += 1
            passed[strategy] += item["ok"]
        if all(value >= 20 for value in passed.values()):
            break

    summary = {}
    for strategy in strategies:
        successful = [row for row in samples if row["strategy"] == strategy and row["ok"]]
        times = sorted(row["cliMillis"] for row in successful)
        n = len(times)
        summary[strategy] = {
            "n": n, "attempts": attempts[strategy], "failed": attempts[strategy] - n,
            "p50Millis": (times[(n - 1) // 2] + times[n // 2]) / 2 if n else None,
            "p95Millis": times[math.ceil(.95 * n) - 1] if n else None,
            "callsPerSuccess": successful[0]["calls"] if n else None,
        }
    report = {"layout": layout, "warmups": warmups, "samples": samples, "summary": summary,
              "expectedCallbacks": total_clicks, "unexpectedCallbacks": 0}
    write_json(project / "indexed-perf.json", report)
    print(f"{width}x{height} indexed comparison: {json.dumps(summary)}", flush=True)
    return all(value >= 20 for value in passed.values())


def run_index_scale(base, unity, upm=None):
    project = project_at(base, "ui-index-scale", {
        "com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}", "com.unity.ugui": "1.0.0",
    })
    folder = project / "Assets/Editor"
    folder.mkdir()
    shutil.copyfile(FIXTURES / "PrepareUiIndexScale.cs", folder / "PrepareUiIndexScale.cs")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        write_json(project / ".unity-agent/config.json", {"version": 1, "bridge": {"preferredPort": sock.getsockname()[1]}})
    editor = subprocess.Popen([str(unity), "-batchmode", "-nographics", "-projectPath", str(project),
                               "-logFile", str(project / "editor.log"), "-executeMethod", "PrepareUiIndexScale.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rows = []
    try:
        wait_for_editor(project, editor, "indexed scale fixture")
        if upm:
            lock = json.loads((project / "Packages/packages-lock.json").read_text())
            assert lock["dependencies"]["com.mk.unity-agent-bridge"]["source"] == "local-tarball"
        response = project / "ui-index-scale-reply.txt"

        def mutate(size, name):
            request = project / "ui-index-scale-request.txt"
            staging = request.with_suffix(".pending")
            staging.write_text(f"{size}:{name}")
            staging.replace(request)
            until = time.monotonic() + 60
            while time.monotonic() < until:
                if editor.poll() is not None:
                    raise RuntimeError("scale fixture exited during mutation")
                if response.is_file():
                    state = response.read_text()
                    response.unlink()
                    assert state == "ok", state
                    return
                time.sleep(0.1)
            raise TimeoutError("fixture mutation did not finish")

        for size in (10, 100, 1000):
            root = f"Assets/Bench{size}"
            for stage, change, count in (("cold", None, size), ("warm", None, 0),
                                         ("single", "Loose", 1), ("dependency", "Base", 2)):
                if change:
                    mutate(size, change)
                metrics = []
                result = cli(project, "ui-index", "sync", "--root", root, "--timeout", 120,
                             metrics=metrics, timeout=150)
                assert result["scanned"] == count and result["unchanged"] == size - count, result
                assert result["controlsScanned"] == count and result["prefabs"] == size, result
                rows.append({"size": size, "stage": stage, "sync": result, "client": metrics[0]})

            timings = []
            for _ in range(10):
                cli_metrics = []
                found = cli(project, "ui-index", "find", "--root", root, "Bench", "--type", "Button",
                            "--limit", 1, metrics=cli_metrics)
                assert found["controls"] and found["ambiguous"] and not found["liveVerified"], found
                timings.extend(cli_metrics)
            target = found["controls"][0]["id"]
            exact = []
            for _ in range(10):
                cli_metrics = []
                pair = cli(project, "ui-index", "find", "--root", root, "--id", target, metrics=cli_metrics)
                assert len(pair["controls"]) == 1 and not pair["ambiguous"], pair
                exact.extend(cli_metrics)
            rows.append({"size": size, "stage": "find-contains", "clientSamples": timings})
            rows.append({"size": size, "stage": "find-id", "clientSamples": exact})
        write_json(project / "ui-index-scale.json", rows)
        print(f"Indexed scale: {len(rows)} cases recorded ({project})", flush=True)
    finally:
        terminate(editor)


def terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def pointer_control(project, command):
    pending = project / "pointer-control.pending"
    pending.write_text(command)
    pending.rename(project / "pointer-control.request")


def pointer_control_reply(project, command, marker):
    reply = project / marker
    reply.unlink(missing_ok=True)
    pointer_control(project, command)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if reply.is_file():
            value = reply.read_text()
            if value:
                return value
        time.sleep(.05)
    raise AssertionError(f"{project}: fixture command {command!r} did not reply")


def assert_no_virtual_pointer(project):
    value = pointer_control_reply(project, "inspect", "pointer-device-count.txt")
    assert value == "0", (project, "virtual device remains registered", value)


def sample_alternate_view(project):
    value = pointer_control_reply(project, "alternate-view", "pointer-alternate-view.txt")
    assert value != "unavailable", (project, "alternate Game View could not be created")
    original, alternate, focused = map(int, value.split(","))
    assert original and alternate and original != alternate, value
    return {"originalViewId": original, "alternateViewId": alternate, "focusedViewId": focused}


def close_alternate_view(project):
    value = pointer_control_reply(project, "close-alternate", "pointer-alternate-closed.txt")
    assert value == "closed", value


def verify_pointer_refusal(project, code, *, evidence):
    # Valid on the wire but too small for this fixture's view. If focus changes during
    # the check, the reference-size guard still prevents dispatch.
    track = project / "refused-trajectory.json"
    write_json(track, {"referenceWidth": 2, "referenceHeight": 2, "points": [
        {"atMs": 0, "x": 0, "y": 0},
        {"atMs": 500, "x": 1, "y": 0},
    ]})
    reply = cli(project, "game-view-gesture", "run", "--backend", "input-system",
                "--trajectory", track, "--frame-token", "0" * 32, expected=code)
    status = cli(project, "game-view-gesture", "status")
    assert reply.get("jobId") is None and status["activeJobId"] is None, (reply, status)
    assert reply["message"] == status["message"], (reply, status)
    assert_no_virtual_pointer(project)
    write_json(project / evidence, {"reply": reply, "status": status, "virtualDeviceCount": 0})


class PointerForegroundUnavailable(AssertionError):
    """The integration could not start; do not count a foreground run as tested."""


def run_pointer_input_probe(base, unity, *, rotate_camera, backend, input_mode, upm=None, focus_timeout=90,
                            realtime=False, mac_launch_services=False, vision_python=None, benchmark_options=None,
                            verify_focus=False):
    title = "camera" if rotate_camera else "world-object"
    deps = {"com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}",
            "com.unity.modules.jsonserialize": "1.0.0", "com.unity.modules.physics": "1.0.0"}
    if input_mode != "legacy":
        deps["com.unity.inputsystem"] = "1.7.0"
    project = project_at(base, title, deps)
    if input_mode != "legacy":
        flag = 1 if input_mode == "input-system" else 2
        (project / "ProjectSettings/ProjectSettings.asset").write_text(
            "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!129 &1\n"
            f"PlayerSettings:\n  serializedVersion: 26\n  productName: PointerFixture\n  activeInputHandler: {flag}\n"
        )
    for directory in ("Assets/Editor", "Assets/Scenes"):
        (project / directory).mkdir()
    shutil.copyfile(FIXTURES / "PointerInputFixture.cs", project / "Assets/PointerInputFixture.cs")
    shutil.copyfile(FIXTURES / "PreparePointerInput.cs", project / "Assets/Editor/PreparePointerInput.cs")
    if rotate_camera:
        (project / "rotate-camera.fixture").touch()
    if realtime:
        (project / "realtime-vision.fixture").touch()
        if realtime == "action":
            (project / "realtime-vision-action.fixture").touch()
        if realtime in {"track", "guards", "occlusion", "watch", "benchmark", "reload"}:
            (project / "realtime-vision-track.fixture").touch()
        if realtime == "reload":
            (project / "realtime-vision-reload.fixture").touch()
        if realtime == "benchmark":
            (project / "realtime-vision-benchmark.fixture").touch()
        shutil.copyfile(FIXTURES / "RealtimeVisionTarget.cs", project / "Assets/RealtimeVisionTarget.cs")
        shutil.copyfile(FIXTURES / "RealtimeVisionProbe.cs", project / "Assets/Editor/RealtimeVisionProbe.cs")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        capture = {"screenshot": {"enabled": True, "allowAgentRequest": True, "agentImageAccess": "allow"}}
        if realtime in {"wire", "action", "track", "guards", "occlusion", "watch", "benchmark", "reload"}:
            capture["realtime"] = {"enabled": True}
        if realtime == "benchmark":
            capture["screenshot"]["maxPerSession"] = benchmark_options["count"] + 5
        write_json(project / ".unity-agent/config.json", {"version": 1, "bridge": {"preferredPort": probe.getsockname()[1]},
                   "capture": capture})
    args = [str(unity), "-projectPath", str(project), "-logFile", str(project / "editor.log"),
            "-executeMethod", "PreparePointerInput.Setup"]
    launch = ["/usr/bin/open", "-n", "-W", "-a", str(unity.parents[2]), "--args", *args[1:]] \
        if mac_launch_services else args
    launch_started = time.monotonic()
    editor = subprocess.Popen(launch, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_editor(project, editor, title)
        if backend == "production":
            verify_pointer_refusal(project, "not_in_play_mode", evidence="production-refused-edit-mode.json")
        cli(project, "play", "--scene", "Assets/Scenes/PointerInput.unity", timeout=70)
        if verify_focus:
            verify_authorized_game_view_focus(project, title, focus_timeout=focus_timeout)
            return
        if realtime == "action":
            verify_realtime_action(project, title, focus_timeout=focus_timeout, worker_python=vision_python)
            return
        if realtime in {"track", "occlusion", "watch"}:
            verify_realtime_tracking(project, title, focus_timeout=focus_timeout, worker_python=vision_python,
                                     expect_loss=realtime == "occlusion", watch_live=realtime == "watch",
                                     installed_worker=upm is not None)
            return
        if realtime == "guards":
            verify_realtime_gesture_guards(project, title, focus_timeout=focus_timeout)
            return
        if realtime == "reload":
            verify_realtime_reload(project, title, focus_timeout=focus_timeout)
            return
        if realtime == "benchmark":
            from realtime_vision_benchmark import run_fixture
            run_fixture(project, title, **benchmark_options, focus_timeout=focus_timeout, cli=cli,
                        control_reply=pointer_control_reply, watch_capture=collect_live_watch,
                        launch_started=launch_started)
            return
        if realtime == "wire":
            verify_realtime_wire(project, title, focus_timeout=focus_timeout)
            return
        if realtime:
            verify_realtime_capture(project, title, focus_timeout=focus_timeout)
            return
        if backend == "production":
            first = cli(project, "snapshot")
            second = cli(project, "snapshot")
            assert first["gestureFrameToken"] != second["gestureFrameToken"], (first, second)
            assert first["referenceScreen"] == second["referenceScreen"], (first, second)
            verify_player_gesture(project, title, focus_timeout=focus_timeout)
            return
        marker = project / "pointer-driver.txt"
        for mode in ("click", "drag"):
            marker.unlink(missing_ok=True)
            request = project / "pointer-proof.pending"
            request.write_text(f"{backend}:{mode}")
            request.rename(project / "pointer-proof.request")
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if marker.exists() and marker.read_text():
                    break
                time.sleep(0.05)
            outcome = marker.read_text() if marker.is_file() else "timeout"
            assert outcome == "dispatched", f"{title} {mode} ({backend}): {outcome}"
            player = project / "pointer-player.json"
            for _ in range(40):
                try:
                    observation = json.loads(player.read_text())
                    break
                except (ValueError, FileNotFoundError):
                    time.sleep(0.01)
            else:
                raise AssertionError("Player input fixture did not write an observation")
            write_json(project / f"input-{mode}.json", observation)
            assert observation["backend"] == ("legacy" if input_mode == "legacy" else "input-system"), observation
            assert not observation["pressed"], observation
            if mode == "click":
                assert (observation["down"] == observation["up"] == 1 and observation["moved"] == 0
                        and observation["targetChange"] == 0), observation
            else:
                assert observation["down"] == observation["up"] == 2, observation
                assert (observation["moved"] >= 3 and abs(observation["displacement"]) >= 30
                        and abs(observation["targetChange"]) > .25), observation
            print(f"{title} {mode}: {observation}", flush=True)
        if backend == "input-system":
            assert_no_virtual_pointer(project)
            previous = (observation["width"], observation["height"])
            resized = pointer_control_reply(project, "resize", "pointer-resize.txt")
            assert resized != "unsupported", (title, "resize control unavailable")
            requested = tuple(map(int, resized.split("x")))
            assert requested != previous, (title, previous, requested)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                try:
                    current = json.loads(player.read_text())
                    if (current["width"], current["height"]) == requested:
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(.05)
            else:
                raise AssertionError((title, "Player did not observe requested resolution", requested))
            alternate = sample_alternate_view(project)
            close_alternate_view(project)
            cli(project, "stop")
            assert_no_virtual_pointer(project)
            write_json(project / "pointer-fixture-controls.json", {
                "previousSize": previous, "resizedSize": requested, "virtualDeviceCountAfterStop": 0,
                "alternateView": alternate,
            })
    finally:
        if mac_launch_services:
            stop_launch_services_fixture(project, editor)
        terminate(editor)


def stop_launch_services_fixture(project, launch_process):
    # The open PID is not the Editor PID. Only signal an instance whose working directory
    # matches the fresh project created by this invocation.
    try:
        info = json.loads((project / "Library/EditorInstance.json").read_text())
        pid = info["process_id"]
        if type(pid) is not int or pid <= 1:
            return
        cwd = subprocess.run(["/usr/sbin/lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                             capture_output=True, text=True, timeout=5, check=False)
        if f"n{project.resolve()}" not in cwd.stdout.splitlines():
            return
        os.kill(pid, signal.SIGTERM)
        launch_process.wait(timeout=15)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        pass


def verify_realtime_capture(project, title, *, focus_timeout):
    def wait_for_focus(stage):
        pointer_control(project, "focus")
        end = time.monotonic() + focus_timeout
        reported = False
        while not (ready := cli(project, "game-view-gesture", "status")).get("ready"):
            if not reported:
                print(f"{title}: leave the fixture's Game tab focused for {stage} "
                      f"({ready.get('reason')}; timeout {focus_timeout}s)", flush=True)
                reported = True
            if time.monotonic() >= end:
                raise PointerForegroundUnavailable(f"{title}/{stage}: {ready.get('reason')} ({project})")
            time.sleep(.3)

    wait_for_focus("snapshot setup")
    target = (640, 480) if title == "camera" else (480, 640)
    layout_reply = pointer_control_reply(project, f"vision-layout-{target[0]}x{target[1]}", "pointer-resize.txt")
    assert layout_reply == f"{target[0]}x{target[1]}", layout_reply
    shots = []
    for _ in range(5):
        cli(project, "snapshot", metrics=shots)
    write_json(project / "render-legacy-snapshot.json", shots)

    def run_trial(mode):
        result = project / "render-sampling.json"
        result.unlink(missing_ok=True)
        pending = project / "render-sampling.pending"
        pending.write_text(mode)
        pending.rename(project / "render-sampling.request")
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if result.is_file():
                value = json.loads(result.read_text())
                write_json(project / f"render-{mode}.json", value)
                assert not value.get("error"), value
                return value
            time.sleep(.05)
        raise AssertionError(f"{title}: did not complete render trial ({mode})")

    (project / "render-timing-ready.txt").write_text("ready")
    wait_for_focus("continuous sampling (about 15 seconds)")
    baseline = run_trial("baseline")
    if baseline["focusMisses"]:
        raise PointerForegroundUnavailable((title, "foreground changed during baseline", baseline["focusMisses"]))
    reading = run_trial("async")
    if reading["focusMisses"]:
        raise PointerForegroundUnavailable((title, "foreground changed during capture", reading["focusMisses"],
                                           reading["submitted"], len(reading["samples"])))
    ticks = reading["clockHz"]
    rows = reading["samples"]
    assert len(rows) >= 2, (title, "no visual sequence", reading["submitted"], reading["errors"])
    nearest = lambda values: sorted(values)[math.ceil(len(values) * .95) - 1]
    stats = {
        "effectiveFps": len(rows) / reading["elapsedSeconds"],
        "activeSpanFps": (len(rows) - 1) * ticks / (rows[-1]["captured"] - rows[0]["captured"]),
        "focusMisses": reading["focusMisses"],
        "readbackP95Ms": nearest([(x["published"] - x["captured"]) / ticks * 1000 for x in rows]),
        "frameP95Ms": nearest(reading["playerFrameMs"]),
        "baselineFrameP95Ms": nearest(baseline["playerFrameMs"]),
        "peakManagedBytes": reading["peakManagedBytes"],
        "baselinePeakManagedBytes": baseline["peakManagedBytes"],
        "peakUnityAllocatedBytes": reading["peakUnityAllocatedBytes"],
        "baselinePeakUnityAllocatedBytes": baseline["peakUnityAllocatedBytes"],
        "renderOffsetCounts": {},
    }
    for row in rows:
        offset = (row["playerFrame"] - row["rendered"]) & 65535
        stats["renderOffsetCounts"][str(offset)] = stats["renderOffsetCounts"].get(str(offset), 0) + 1
    write_json(project / "render-metrics.json", stats)
    print(f"{title}: {stats}", flush=True)
    assert all(r["orientation"] and (r["layoutWidth"], r["layoutHeight"]) == target for r in rows), rows[:3]
    assert all(b["rendered"] > a["rendered"] for a, b in zip(rows, rows[1:])), rows
    assert set(stats["renderOffsetCounts"]) == {"0"}, stats
    assert reading["errors"] == 0 and stats["effectiveFps"] >= 18 and stats["readbackP95Ms"] <= 85, stats
    guards = run_trial("guards")
    guard_keys = ("sameSizeSceneInvalidated", "sceneRecovered", "focusInvalidated", "focusRecovered",
                  "pauseInvalidated", "pauseRecovered", "stallExpired", "stallRecovered", "stoppedFrameCleared")
    assert all(guards[key] for key in guard_keys), (title, guards)
    print(f"{title}: scene, focus, pause, stall and stop frame guards passed", flush=True)


def verify_realtime_wire(project, title, *, focus_timeout):
    from unityctl.client import BridgeClient, BridgeClientError, require_bridge_route
    from unityctl.discovery import discover
    from unityctl.realtime_vision import VisionStream

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    require_bridge_route(client, "realtime-vision-v1", "GET", "vision/v1/latest")

    def rejected(action, code):
        try:
            action()
        except BridgeClientError as exc:
            assert exc.code == code, (exc.code, code)
        else:
            raise AssertionError(f"expected {code}")

    reader = VisionStream(client)
    rejected(lambda: reader.start("missing"), "vision_session_changed")
    pointer_control(project, "focus")
    end = time.monotonic() + focus_timeout
    print(f"{title}: waiting for main Game View for binary stream", flush=True)
    while not (ready := client.get("game-view-gesture/status")).get("ready"):
        if time.monotonic() >= end:
            raise PointerForegroundUnavailable((title, ready.get("reason")))
        time.sleep(.2)

    session = project / ".unity-agent" / "sessions" / "vision-wire"
    session.mkdir(parents=True)
    client.start_session(session.name, str(session))
    count, last = 0, 0
    data = []
    try:
        reader.start(session.name)
        rejected(lambda: VisionStream(client).start(session.name), "vision_busy")
        end = time.monotonic() + 6
        while time.monotonic() < end and count < 30:
            frame = reader.latest(after=last)
            if frame is None:
                time.sleep(.01)
                continue
            assert frame.id > last and frame.reference_width > 0
            assert len(frame.rgba) == frame.width * frame.height * 4
            # Validate the payload from the actual front pixel buffer, not a guessed header.
            def channel(x, y, c):
                return frame.rgba[4 * (int(y * frame.height) * frame.width + int(x * frame.width)) + c]
            assert channel(.057, .062, 0) > 200 and channel(.93, .89, 2) > 200
            last = frame.id
            data.append({"frameId": last, "epoch": frame.epoch, "width": frame.width, "height": frame.height})
            count += 1
        assert count == 30, (title, count)
        lease = reader.lease
        reader.close()
        reader.lease = lease
        rejected(reader.latest, "vision_stream_closed")
        reader.lease = None
    finally:
        try:
            reader.close()
        finally:
            client.post("session/end", {"requiredSessionId": session.name})
    write_json(project / "vision-wire.json", data)
    print(f"{title}: 30 authenticated binary RGBA frames and wrong-session/closed stream rejections passed", flush=True)


def verify_realtime_action(project, title, *, focus_timeout, worker_python):
    from unityctl.client import BridgeClient
    from unityctl.discovery import discover

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    template = project / "vision-test-cue.ppm"
    # This is an independently declared visual template for the fixture.
    colors = ((255, 0, 255), (0, 255, 0))
    pattern = (1, 0, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0)
    template.write_bytes(b"P6\n28 38\n255\n" + bytes(
        channel for y in range(38) for x in range(28)
        for channel in colors[pattern[(4 * y // 38) * 4 + 4 * x // 28]]
    ))
    profile = project / "vision-profile.json"
    write_json(profile, {"roi": [.42, .70, .58, .87], "threshold": .75, "ambiguityMargin": .08,
                         "start": [.41, .45], "end": [.73, .45], "durationMs": 300})
    pointer_control(project, "focus")
    deadline = time.monotonic() + focus_timeout
    while not (ready := client.get("game-view-gesture/status")).get("ready"):
        if time.monotonic() >= deadline:
            raise PointerForegroundUnavailable((title, ready.get("reason")))
        time.sleep(.25)
    size = pointer_control_reply(project, "vision-layout-480x640", "pointer-resize.txt")
    assert size == "480x640", size
    session = project / ".unity-agent" / "sessions" / "vision-action"
    session.mkdir(parents=True)
    client.start_session(session.name, str(session))
    events = project / "vision-worker.jsonl"
    worker_env = {**os.environ, "PYTHONPATH": str(ROOT / "src" / "unityctl")}

    def records():
        data = events.read_text()
        return [json.loads(line) for line in data.splitlines() if line.endswith("}")]

    try:
        with events.open("w") as output, (project / "vision-worker.log").open("w") as errors:
            worker = subprocess.Popen([str(worker_python), "-m", "unityctl.realtime_vision_worker",
                                       "--project", str(project), "--session-id", session.name,
                                       "--profile", str(profile), "--template", str(template)],
                                      env=worker_env, stdout=output, stderr=errors)
            try:
                end = time.monotonic() + 7
                while time.monotonic() < end and worker.poll() is None:
                    if any(x["event"] == "ready" for x in records()):
                        break
                    time.sleep(.02)
                else:
                    raise AssertionError(("worker not ready; cue not triggered", records()))
                (project / "vision-cue.request").touch()
                assert worker.wait(timeout=12) == 0, records()
            finally:
                terminate(worker)
        emitted = records()
        assert [step["event"] for step in emitted] == ["ready", "detected", "submitted", "gesture_result"], emitted
        result = emitted[-1]["job"]
        assert result["status"] == "succeeded" and result["result"]["released"], result
        player = json.loads((project / "pointer-player.json").read_text())
        assert player["down"] == 1 and player["up"] == 1 and player["moved"] >= 3, player
        assert player["targetChange"] > .25 and not player["virtualPresent"] and not player["pressed"], player
        vision = emitted[1]
        clock = vision["clockHz"]
        cue_tick = int((project / "vision-cue-tick.txt").read_text())
        assert cue_tick <= player["firstDownTick"] <= player["firstMoveTick"] <= player["lastUpTick"], player
        frame_to_input = (player["firstDownTick"] - vision["captureTick"]) * 1000 / clock
        cue_to_input = (player["firstDownTick"] - cue_tick) * 1000 / clock
        write_json(project / "vision-action-report.json", {"frameToConsumedMs": frame_to_input,
                   "cueToConsumedMs": cue_to_input, "player": player, "detectedFrame": vision["frameId"]})
        assert 0 <= frame_to_input <= 150 and 0 <= cue_to_input <= 200, (frame_to_input, cue_to_input)
        print(f"{title}: OpenCV cue → true Input System drag → released; frame-to-player {frame_to_input:.1f} ms",
              flush=True)
    finally:
        client.post("session/end", {"requiredSessionId": session.name})


def read_jsonl(path):
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().split("\n")[:-1]]


def tracking_reversals(rows, truth, clock):
    reversals = []
    for segment_index, segment in enumerate(truth[1:], 1):
        if (rows[-1]["tick"] - segment["tick"]) * 1000 / clock < 250:
            continue  # Release happened before this segment's observation window ended.
        end = truth[segment_index + 1]["tick"] if segment_index + 1 < len(truth) else rows[-1]["tick"]
        actual = [(left, move) for left, move in zip(rows, rows[1:])
                  if segment["tick"] <= move["tick"] <= end and move["state"] == "move"
                  and move["delta"] * segment["sign"] > 1
                  and (move["target"] - left["target"]) * segment["sign"] > .01]
        # The first correct game response is timed; a second response confirms it was sustained.
        assert len(actual) >= 2, (segment, actual)
        response_ms = (actual[0][1]["tick"] - segment["tick"]) * 1000 / clock
        confirm_ms = (actual[1][1]["tick"] - actual[0][1]["tick"]) * 1000 / clock
        assert response_ms <= 200 and confirm_ms <= 150, (segment, response_ms, confirm_ms)
        reversals.append({"segment": segment["segment"], "sign": segment["sign"],
                          "responseMs": response_ms, "confirmationLagMs": confirm_ms})
    assert len(reversals) >= 3 and {r["sign"] for r in reversals} == {-1, 1}, reversals
    return reversals


@contextmanager
def collect_live_watch(project, session_id, enabled, *, report_path=True):
    if not enabled:
        yield None
        return
    from unityctl.watch import create_watch_server

    server, url = create_watch_server(project, session_id=session_id, realtime=True)
    reader_stop = threading.Event()
    observed = {"frames": [], "reasons": [], "errors": []}
    server_thread = threading.Thread(target=server.serve_forever)
    server_thread.start()

    def reader():
        cursor = 0
        while not reader_stop.is_set():
            try:
                with urlopen(url + f"live-frame?after={cursor}", timeout=1) as response:
                    header = response.headers.get("X-Watch-Frame")
                    if header is None:
                        observed["reasons"].append(json.load(response)["code"])
                    else:
                        metadata = json.loads(header)
                        rgba = response.read()
                        width, height = metadata["width"], metadata["height"]
                        assert 0 <= metadata["ageMs"] <= 250
                        assert len(rgba) == 4 * width * height
                        assert metadata["id"] > cursor
                        prefix = "x-vision-"
                        assert not any(key.lower().startswith(prefix) for key in response.headers)
                        def channel(x, y, index):
                            return rgba[4 * (int(y * height) * width + int(x * width)) + index]
                        visible = sum(1 << i for i in range(16) if channel(.105 + i * .036, .062, 0) > 200)
                        assert visible == metadata["playerFrame"] & 0xffff, (visible, metadata)
                        assert channel(.057, .062, 0) > 200 and channel(.93, .89, 2) > 200
                        observed["frames"].append(metadata)
                        cursor = metadata["id"]
            except (OSError, ValueError, AssertionError, KeyError) as error:
                observed["errors"].append(repr(error))
            reader_stop.wait(.11)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()

    def verify_preview_closed():
        # Ask from zero after control ended so the cursor cannot hide a stale frame.
        reader_stop.set()
        reader_thread.join(timeout=2)
        time.sleep(.11)
        with urlopen(url + "live-frame?after=0", timeout=1) as reset:
            if reset.headers.get("X-Watch-Frame") is not None:
                observed["resetCursorAfterStop"] = "stale_frame_returned"
                raise AssertionError("previous frame still available after stream stopped")
            observed["resetCursorAfterStop"] = json.load(reset).get("code")

    try:
        try:
            yield observed
        except Exception:
            if report_path:
                try:
                    verify_preview_closed()
                except (OSError, ValueError, AssertionError) as error:
                    observed["errors"].append(repr(error))
            raise  # Preserve the original failure and retain independent preview evidence.
        if report_path:
            verify_preview_closed()
        with urlopen(url + "state", timeout=1) as state:
            observed["finalState"] = json.load(state)
    finally:
        reader_stop.set()
        reader_thread.join(timeout=2)
        server.shutdown()
        server_thread.join()
        server.server_close()
        if report_path:
            write_json(project / "vision-watch-report.json", observed)


def verify_realtime_tracking(project, title, *, focus_timeout, worker_python, expect_loss=False,
                             watch_live=False, installed_worker=False):
    from unityctl.client import BridgeClient
    from unityctl.discovery import discover

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    size = "640x480" if title == "camera" else "480x640"
    assert pointer_control_reply(project, "vision-layout-" + size, "pointer-resize.txt") == size
    deadline = time.monotonic() + focus_timeout
    while not (ready := client.get("game-view-gesture/status")).get("ready"):
        if time.monotonic() >= deadline:
            raise PointerForegroundUnavailable((title, ready.get("reason")))
        time.sleep(.25)

    session = project / ".unity-agent" / "sessions" / "vision-track"
    session.mkdir(parents=True)
    template = project / "vision-track-cue.ppm"
    colors = ((255, 0, 255), (0, 255, 0))
    pattern = (1, 0, 1, 1, 0, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0)
    template.write_bytes(b"P6\n24 24\n255\n" + bytes(
        channel for y in range(24) for x in range(24)
        for channel in colors[pattern[(y // 6) * 4 + x // 6]]
    ))
    profile = project / "vision-track-profile.json"
    write_json(profile, {"roi": [.15, .47, .85, .67], "threshold": .75,
                         "ambiguityMargin": .08, "maxHoldMs": 2750})
    events = project / "vision-track-worker.jsonl"
    seed = secrets.randbelow(2**31)
    write_json(project / "vision-track-run.json", {"seed": seed, "layout": size,
               "controlledLoss": expect_loss, "expectedHoldMs": 2750,
               "workerFromInstall": installed_worker})
    # A package smoke must not accidentally load the repository module through PYTHONPATH.
    worker_args = [str(worker_python), *(["-I"] if installed_worker else []), "-m", "unityctl.realtime_vision_worker"]
    worker_env = dict(os.environ)
    if installed_worker:
        worker_env.pop("PYTHONPATH", None)
    else:
        worker_env["PYTHONPATH"] = str(ROOT / "src" / "unityctl")
    errors_path = project / "vision-track-worker.log"
    client.start_session(session.name, str(session))
    try:
        with collect_live_watch(project, session.name, watch_live) as viewed, events.open("w") as output, \
                errors_path.open("w") as errors:
            worker = subprocess.Popen([*worker_args,
                                       "--project", str(project), "--session-id", session.name,
                                       "--profile", str(profile), "--template", str(template), "--continuous",
                                       *(["--record-evidence"] if watch_live else [])],
                                      env=worker_env,
                                      stdout=output, stderr=errors)
            try:
                end = time.monotonic() + 7
                while time.monotonic() < end and worker.poll() is None:
                    if any(x["event"] == "ready" for x in read_jsonl(events)):
                        break
                    time.sleep(.02)
                else:
                    pointer = client.get("game-view-gesture/status")
                    raise AssertionError(("worker not ready; track not triggered", {
                        "workerExit": worker.poll(), "pointerReady": pointer.get("ready"),
                        "pointerReason": pointer.get("reason"), "events": read_jsonl(events),
                        "workerStderr": errors_path.read_text()[-1200:],
                    }))
                (project / "render-sampling.request").write_text("passive")
                time.sleep(.45)  # Let the newly focused fixture and initial readbacks settle before the cue.
                pending = project / "vision-track.pending"
                pending.write_text(str(seed))
                pending.rename(project / "vision-track.request")
                if expect_loss:
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline and worker.poll() is None:
                        if sum(row["event"] == "control_observation" for row in read_jsonl(events)) >= 6:
                            (project / "vision-track-hide.request").touch()
                            break
                        time.sleep(.01)
                    else:
                        raise AssertionError(("hold never reached occlusion", read_jsonl(events)[-4:]))
                assert worker.wait(timeout=12) == int(expect_loss), read_jsonl(events)[-8:]
            finally:
                terminate(worker)
                (project / "render-sampling-finish.request").touch()
                end = time.monotonic() + 1
                while time.monotonic() < end and not (project / "render-sampling.json").is_file():
                    time.sleep(.02)
                if watch_live:
                    time.sleep(.3)  # Prove the observer clears after worker closes its stream.
        observations = [row for row in read_jsonl(events) if row["event"] == "control_observation"]
        result = read_jsonl(events)[-1]
        rows = [row for row in read_jsonl(project / "vision-player-input.jsonl") if row["virtualSource"]]
        truth = read_jsonl(project / "vision-track-truth.jsonl")
        assert result["event"] == "control_result" and result["control"]["deviceRemoved"], result
        assert result["reason"] == ("vision_target_lost" if expect_loss else "duration_elapsed"), result
        minimum = 5 if expect_loss else 30
        assert result["control"]["releaseQueued"] and result["control"]["queued"] >= minimum, result
        assert observations[0]["command"] == "begin" and len(observations) >= minimum, observations[:2]
        assert rows[0]["state"] == "down" and rows[-1]["state"] == "up", rows
        assert all(x["state"] == "move" for x in rows[1:-1]), rows
        clock = observations[0]["clockHz"]
        first = (rows[0]["tick"] - observations[0]["captureTick"]) * 1000 / clock
        cue = (rows[0]["tick"] - truth[0]["tick"]) * 1000 / clock
        assert 0 <= first <= 150 and 0 <= cue <= 200, (first, cue)
        if expect_loss:
            assert_no_virtual_pointer(project)
            # Restore visibility and make sure the former controller cannot re-press the pointer.
            write_json(project / "vision-track-occlusion-truth.json", truth)
            pending = project / "vision-track.pending"
            pending.write_text(str(seed))
            pending.rename(project / "vision-track.request")
            time.sleep(.30)
            assert not (project / "vision-track.request").exists()
            assert [row for row in read_jsonl(project / "vision-player-input.jsonl") if row["virtualSource"]] == rows
            assert_no_virtual_pointer(project)
            write_json(project / "vision-occlusion-report.json", {"seed": seed, "terminal": result,
                       "playerMoves": len(rows) - 2, "releaseConsumed": True, "noRePressAfterReveal": True})
            print(f"{title}: target hidden → true player release → no re-press after reveal", flush=True)
            return
        reversals = tracking_reversals(rows, truth, clock)
        assert_no_virtual_pointer(project)
        if watch_live:
            assert not viewed["errors"] and len(viewed["frames"]) >= 12, viewed
            observed_keys = {(row["epoch"], row["frameId"]) for row in observations}
            assert any((frame["epoch"], frame["id"]) in observed_keys for frame in viewed["frames"]), viewed
            actions = [frame["action"] for frame in viewed["frames"] if "action" in frame]
            assert len(actions) >= 8 and all((a["epoch"], a["frameId"]) in observed_keys for a in actions), viewed
            assert viewed["resetCursorAfterStop"] == "vision_preview_unavailable", viewed
            final = viewed["finalState"]
            assert final["sessionId"] == session.name and final["visionEvidence"][-1]["deviceRemoved"], final
        write_json(project / "vision-track-report.json", {"seed": seed, "frameToConsumedMs": first,
                   "cueToConsumedMs": cue, "reversals": reversals, "queued": result["control"]["queued"],
                   "playerMoves": len(rows) - 2, "releaseConsumed": True, "deviceCountAfterRelease": 0})
        print(f"{title}: true changes in movement direction {len(reversals)}; frame-to-player {first:.1f} ms",
              flush=True)
    finally:
        client.post("session/end", {"requiredSessionId": session.name})


def verify_realtime_gesture_guards(project, title, *, focus_timeout):
    from unityctl.client import BridgeClient, BridgeClientError
    from unityctl.discovery import discover
    from unityctl.realtime_vision import VisionStream

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    size = "640x480" if title == "camera" else "480x640"
    assert pointer_control_reply(project, "vision-layout-" + size, "pointer-resize.txt") == size
    deadline = time.monotonic() + focus_timeout
    while not (ready := client.get("game-view-gesture/status")).get("ready"):
        if time.monotonic() >= deadline:
            raise PointerForegroundUnavailable((title, ready.get("reason")))
        time.sleep(.25)
    session = project / ".unity-agent" / "sessions" / "vision-guards"
    session.mkdir(parents=True)
    client.start_session(session.name, str(session))
    results = []
    play_stopped = False

    def rejected(code, callback):
        try:
            callback()
        except BridgeClientError as exc:
            assert exc.code == code, (exc.code, code)
        else:
            raise AssertionError(("expected rejection", code))

    def entries():
        return [row for row in read_jsonl(project / "vision-player-input.jsonl") if row["virtualSource"]]

    def next_frame(stream, after=0):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            frame = stream.latest(after=after, for_control=True)
            if frame is not None:
                return frame
            time.sleep(.01)
        raise AssertionError(("no fresh frame", after))

    def current_player():
        end = time.monotonic() + 1
        while time.monotonic() < end:
            try:
                return json.loads((project / "pointer-player.json").read_text())
            except (OSError, ValueError):
                time.sleep(.01)
        raise AssertionError("missing player input probe")

    def wait_down(count):
        deadline = time.monotonic() + .25
        while time.monotonic() < deadline:
            new = entries()[count:]
            if new:
                assert [row["state"] for row in new] == ["down"], new
                return
            time.sleep(.005)
        raise AssertionError(("player did not consume the first press", entries()[count:]))

    def begin(stream, frame):
        return stream.control("begin", frame=frame, point=(.50, .50))["controlId"]

    def wait_ended(stream, control_id):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            row = stream.control("status", control_id=control_id)
            if row["state"] == "ended":
                assert row["deviceRemoved"], row
                return row
            time.sleep(.025)
        raise AssertionError(("control did not end", control_id))

    try:
        stream = VisionStream(client)
        stream.start(session.name)
        try:
            frame = next_frame(stream)
            before = len(entries())
            time.sleep(.15)
            rejected("vision_frame_stale", lambda: begin(stream, frame))
            rejected("vision_stream_closed", lambda: stream.post("control", {
                "command": "begin", "streamId": "0" * 32, "frameRef": frame.frame_ref,
                "backend": "input-system", "x": .5, "y": .5}))
            assert len(entries()) == before
            assert_no_virtual_pointer(project)
            results.append({"case": "expired_and_foreign_before_begin", "expected": "no player input"})

            for case, expected in (
                ("replay_and_parallel", "gesture_cancelled"),
                ("no_more_observations", "vision_control_observation_timeout"),
                ("stall", "gesture_frame_stalled"),
                ("blur", "game_view_not_focused"),
                ("same_size_scene_change", "gesture_context_changed"),
                ("device_preempted", "pointer_device_changed"),
                ("explicit_cancel", "gesture_cancelled"),
                ("stream_disconnect", "vision_control_observation_timeout"),
            ):
                frame = next_frame(stream, frame.id)
                before = len(entries())
                control_id = begin(stream, frame)
                wait_down(before)
                # Every fault happens after an observed real press and with no pending move.
                if case == "replay_and_parallel":
                    rejected("vision_frame_stale", lambda: stream.control("update", control_id=control_id,
                                                                          frame=frame, point=(.8, .5)))
                    rejected("interaction_busy", lambda: begin(stream, frame))
                    rejected("vision_control_closed", lambda: stream.control("cancel", control_id="0" * 32))
                    static = {
                        "backend": "input-system", "referenceWidth": frame.reference_width,
                        "referenceHeight": frame.reference_height, "frameToken": "0" * 32,
                        "points": [{"atMs": 0, "x": 12, "y": 12}, {"atMs": 200, "x": 70, "y": 12}],
                    }
                    rejected("interaction_busy", lambda: client.post("game-view-gesture/start", static))
                    stream.control("cancel", control_id=control_id)
                if case == "stall":
                    assert pointer_control_reply(project, "vision-stall", "pointer-stall.txt") == "stalled"
                if case == "blur":
                    assert "focused=PointerProbeOtherWindow" in pointer_control_reply(project, "blur", "pointer-focus.txt")
                if case == "same_size_scene_change":
                    old_size = (frame.reference_width, frame.reference_height)
                    changed = pointer_control_reply(project, "change-scene", "pointer-scene-change.txt")
                    assert len(set(changed.split(","))) == 2, changed
                    after_player = current_player()
                    assert (after_player["width"], after_player["height"]) == old_size, after_player
                if case == "explicit_cancel":
                    stream.control("cancel", control_id=control_id)
                if case == "device_preempted":
                    assert pointer_control_reply(project, "vision-preempt", "pointer-preempt.txt") == "vision-preempt"
                if case == "stream_disconnect":
                    stream.connection.close()  # No stop/cancel: verify the Unity wall-clock watchdog.
                    time.sleep(.23)
                done = wait_ended(stream, control_id)
                assert done["reason"] == expected and not done["releaseQueued"], (case, done)
                if case == "device_preempted":
                    assert pointer_control_reply(project, "vision-clear-preempt", "pointer-preempt.txt") == "vision-clear-preempt"
                assert_no_virtual_pointer(project)
                after = current_player()
                assert not after["pressed"] and not after["virtualPresent"], (case, after)
                assert [row["state"] for row in entries()[before:]] == ["down"], (case, entries()[before:])
                rejected("vision_control_closed", lambda: stream.control("update", control_id=control_id,
                                                                          frame=frame, point=(.8, .5)))
                results.append({"case": case, "status": done, "deviceCountAfterAbort": 0})
                if case == "blur":
                    pointer_control_reply(project, "focus", "pointer-focus.txt")

            frame = next_frame(stream, frame.id)
            before = len(entries())
            control_id = begin(stream, frame)
            wait_down(before)
            cli(project, "stop")
            play_stopped = True
            assert_no_virtual_pointer(project)
            assert all(row["state"] != "move" for row in entries()[before:])
            results.append({"case": "exit_play_mode", "deviceCountAfterAbort": 0})
        finally:
            try:
                stream.close()
            except BridgeClientError as exc:
                if exc.code != "vision_stream_closed":
                    raise
    finally:
        write_json(project / "vision-guards-report.json", results)
        try:
            client.post("session/end", {"requiredSessionId": session.name})
        except BridgeClientError as exc:
            if not play_stopped or exc.code != "session_changed":
                raise
    print(f"{title}: {len(results)} real-player safety checks passed", flush=True)


def maintain_fixture_hold_until_reload(stream, control_id, frame_id, point, before, *, seconds=1.25):
    """Keep the test press still from fresh frames until the teardown callback starts."""
    from unityctl.client import BridgeClientError

    until = time.monotonic() + seconds
    updates, reason = 0, "window_elapsed"
    while time.monotonic() < until:
        if before.is_file():
            reason = "reload_callback"
            break
        try:
            frame = stream.latest(after=frame_id, for_control=True)
            if before.is_file():
                reason = "reload_callback"
                break
            if frame is None:
                time.sleep(.006)
                continue
            if time.monotonic() >= until:
                break  # A slow response may arrive after the test window; don't renew the hold.
            frame_id = frame.id
            reply = stream.control("update", control_id=control_id, frame=frame, point=point)
            if reply.get("state") != "active":
                reason = reply.get("reason") or "control_ended"
                break
            updates += 1
        except BridgeClientError as exc:
            if exc.code == "vision_frame_stale":
                continue
            reason = exc.code
            break  # Do not retry control after losing the stream, backend or focus.
    return {"updates": updates, "stoppedBy": reason}


def verify_realtime_reload(project, title, *, focus_timeout):
    from unityctl.client import BridgeClient, BridgeClientError
    from unityctl.discovery import DiscoveryError, discover
    from unityctl.realtime_vision import VisionStream

    info = discover(project)
    client = BridgeClient(info.base_url, info.token)
    assert pointer_control_reply(project, "vision-layout-480x640", "pointer-resize.txt") == "480x640"
    until = time.monotonic() + focus_timeout
    while not (ready := client.get("game-view-gesture/status")).get("ready"):
        if time.monotonic() >= until:
            raise PointerForegroundUnavailable((title, ready.get("reason")))
        time.sleep(.25)
    session = project / ".unity-agent" / "sessions" / "vision-reload"
    session.mkdir(parents=True)
    client.start_session(session.name, str(session))
    old = VisionStream(client)
    current = client
    try:
        old.start(session.name)
        until = time.monotonic() + 3
        frame = None
        while frame is None and time.monotonic() < until:
            frame = old.latest(for_control=True)
            if frame is None:
                time.sleep(.01)
        assert frame is not None
        before_player = read_jsonl(project / "vision-player-input.jsonl")
        point = (.5, .5)
        lease = old.control("begin", frame=frame, point=point)
        until = time.monotonic() + .4
        while time.monotonic() < until:
            fresh = read_jsonl(project / "vision-player-input.jsonl")[len(before_player):]
            if any(row["virtualSource"] and row["state"] == "down" for row in fresh):
                break
            time.sleep(.004)
        else:
            raise AssertionError("fixture never consumed the held pointer before reload")
        before_marker = project / "vision-reload-before.txt"
        after_marker = project / "vision-reload-after.txt"
        pointer_control(project, "vision-script-reload")
        hold = maintain_fixture_hold_until_reload(old, lease["controlId"], frame.id, point, before_marker)
        write_json(project / "vision-reload-hold.json", hold)
        if hold["stoppedBy"] == "window_elapsed" and not before_marker.is_file():
            # If the user preference defers reload, don't keep a press active while collecting diagnostics.
            try:
                old.control("cancel", control_id=lease["controlId"])
            except BridgeClientError:
                pass  # Existing focus/freshness and ownership guards must still clean up independently.
        until = time.monotonic() + 35
        while time.monotonic() < until and (not after_marker.is_file() or not after_marker.read_text()):
            time.sleep(.05)
        assert after_marker.is_file(), "script reload not observed"
        previous, held_at_reload = before_marker.read_text().split(",")
        latest = after_marker.read_text()
        assert previous != latest, (previous, latest)
        until = time.monotonic() + 20
        while time.monotonic() < until:
            try:
                restored = discover(project)
                current = BridgeClient(restored.base_url, restored.token, timeout_seconds=1)
                current.get_status()
                break
            except (DiscoveryError, BridgeClientError):
                time.sleep(.15)
        else:
            raise AssertionError("Bridge did not recover after script reload")
        assert_no_virtual_pointer(project)
        replacement = VisionStream(current)
        replacement.lease = old.lease
        try:
            for operation in (replacement.latest,
                              lambda: replacement.control("begin", frame=frame, point=(.75, .5))):
                try:
                    operation()
                except BridgeClientError as rejected:
                    assert rejected.code == "vision_stream_closed", rejected.code
                else:
                    raise AssertionError("pre-reload frame or stream survived script reload")
        finally:
            replacement.connection.close()
        remaining = read_jsonl(project / "vision-player-input.jsonl")[len(before_player):]
        assert sum(r["virtualSource"] and r["state"] == "down" for r in remaining) == 1
        assert not any(r["virtualSource"] and r["state"] == "move" for r in remaining)
        removal = project / "vision-reload-removal.txt"
        witness = removal.read_text().split(",") if removal.is_file() else None
        held_removed_by_reload = witness == [previous, "True", "True", "True"]
        write_json(project / "vision-reload-report.json",
                   {"previousDomain": previous, "newDomain": latest, "heldAtFixtureCallback": int(held_at_reload),
                    "devicesAfterReload": 0, "preReloadReadAndInputRejected": True,
                    "heldAtReloadVerified": held_removed_by_reload, "removalWitness": witness})
        assert held_removed_by_reload, ("no held-pointer removal on the Bridge reload path", witness)
        print(f"{title}: real hold before script reload, zero residual devices and old commands rejected", flush=True)
    finally:
        old.connection.close()
        try:
            current.post("session/end", {"requiredSessionId": session.name})
        except BridgeClientError as exc:
            if exc.code != "session_changed":
                raise


def verify_authorized_game_view_focus(project, title, *, focus_timeout):
    from unityctl.watch import create_watch_server

    command = "game-view-gesture"
    cli(project, command, "focus", expected="game_view_focus_confirmation_required")
    cli(project, command, "focus", "--confirm", expected="game_view_focus_not_allowed")
    config = project / ".unity-agent/config.json"
    write_json(config, {**json.loads(config.read_text()), "interaction": {"allowGameViewFocus": True}})
    deadline = time.monotonic() + focus_timeout
    while time.monotonic() < deadline:
        if cli(project, command, "status")["ready"]:
            break
        time.sleep(.2)
    else:
        raise PointerForegroundUnavailable((title, "initial foreground Game View unavailable"))

    stale = cli(project, "snapshot")
    width, height = (stale["referenceScreen"][k] for k in ("width", "height"))
    path = project / "focus-trajectory.json"
    write_json(path, {"referenceWidth": width, "referenceHeight": height, "points": [
        {"atMs": 0, "x": int(width * .30), "y": int(height * .50)},
        {"atMs": 400, "x": int(width * .60), "y": int(height * .50)},
    ]})
    session = cli(project, "agent-run", "start", "--name", "authorized-focus")["sessionId"]
    step = ("agent-run", "step", "--session-id", session, "--why", "核验聚焦及实际玩家手势")
    pointer_control(project, "blur")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if cli(project, command, "status").get("reason") == "game_view_not_focused":
            break
        time.sleep(.05)
    else:
        raise AssertionError("fixture did not switch to a non-Game editor tab")
    refused = cli(project, *step, "--", command, "status")
    assert refused["reason"] == "game_view_not_focused" and not refused["ready"], refused
    before = json.loads((project / "pointer-player.json").read_text())
    cli(project, *step, "--", command, "focus", "--confirm")
    ready = cli(project, *step, "--expect", "ready=true", "--", command, "status")
    assert ready["ready"] and not ready["busy"], ready
    after_focus = json.loads((project / "pointer-player.json").read_text())
    assert (after_focus["down"], after_focus["moved"], after_focus["up"]) == (
        before["down"], before["moved"], before["up"]), after_focus
    cli(project, command, "run", "--backend", "input-system", "--trajectory", path,
        "--frame-token", stale["gestureFrameToken"], expected="gesture_frame_stale")
    fresh = cli(project, *step, "--", "snapshot")
    result = cli(project, *step, "--frame", Path(fresh["path"]).name, "--", command, "run",
                 "--backend", "input-system", "--trajectory", path)
    assert result["inputDispatched"] and result["released"], result
    actual = json.loads((project / "pointer-player.json").read_text())
    assert actual["down"] == before["down"] + 1 and actual["up"] == before["up"] + 1, actual
    assert actual["moved"] > before["moved"], actual
    assert abs(actual["targetChange"] - before["targetChange"]) > .01, actual
    assert_no_virtual_pointer(project)
    cli(project, "agent-run", "finish", "--session-id", session)
    server, url = create_watch_server(project, session_id=session)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with urlopen(url + "state", timeout=2) as response:
            watch = json.load(response)
        assert watch["sessionId"] == session
        codes = {r.get("code") for r in watch["events"] if r.get("type") == "step-finished"}
        assert {"game_view_not_focused", "game_view_focus_requested", "game_view_ready"} <= codes, codes
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    write_json(project / "authorized-focus-report.json",
               {"sessionId": session, "refusedBefore": refused["reason"], "readyAfter": ready["ready"],
                "oldFrameRejected": True, "focusSentNoInput": True, "gameConsumedDragAndRelease": True,
                "watchRecordedBothStates": True})
    print(f"{title}: authorized focus, checked live readiness and actual drag", flush=True)


def verify_player_gesture(project, title, *, focus_timeout):
    entry = "game-view-gesture"
    state_file = project / "pointer-player.json"

    def player():
        try:
            return json.loads(state_file.read_text())
        except (OSError, ValueError):
            return {}

    def until(read, check, label, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = read()
            if check(value):
                return value
            time.sleep(.05)
        raise AssertionError((title, label, value))

    def status():
        return cli(project, entry, "status")

    def focus():
        pointer_control(project, "focus")
        info = status()
        if not info.get("ready"):
            print(f"{title}: focus this fixture's Game tab (not the game image) within {focus_timeout}s "
                  f"({info.get('reason')})", flush=True)
        try:
            return until(status, lambda r: r.get("ready") is True, "front Game View", timeout=focus_timeout)
        except AssertionError as exc:
            last = status()
            if last.get("ready") is True:
                return last
            code = last.get("reason")
            if code in {"game_view_application_background", "game_view_not_focused"}:
                verify_pointer_refusal(project, code, evidence="production-refused-unfocused.json")
                print(f"{title}: {code}, no job or virtual device created", flush=True)
                raise PointerForegroundUnavailable((title, code)) from exc
            raise

    def job(job_id):
        return cli(project, entry, "status", "--job-id", job_id)["job"]

    def trajectory(info, name, duration=500, wrong_size=False):
        w, h = info["referenceWidth"], info["referenceHeight"]
        path = project / f"{name}-trajectory.json"
        write_json(path, {"referenceWidth": w + int(wrong_size), "referenceHeight": h, "points": [
            {"atMs": 0, "x": int(w * .35), "y": int(h * .5)},
            {"atMs": duration, "x": int(w * .50), "y": int(h * .5)},
        ]})
        return path

    info = focus()
    assert info["backends"] == ["input-system"], info
    track = trajectory(info, "valid")
    wrong = trajectory(info, "wrong-size", wrong_size=True)
    negative_frame = cli(project, "snapshot")
    reference_args = ("--frame-token", negative_frame["gestureFrameToken"])
    cli(project, entry, "run", "--backend", "legacy", "--trajectory", track, *reference_args,
        expected="pointer_backend_unavailable")
    cli(project, entry, "run", "--backend", "input-system", "--trajectory", wrong, *reference_args,
        expected="game_view_resized")
    change = pointer_control_reply(project, "change-scene", "pointer-scene-change.txt")
    before_scene, after_scene = map(int, change.split(","))
    assert before_scene != after_scene, change
    now = status()
    assert (now["referenceWidth"], now["referenceHeight"]) == (info["referenceWidth"], info["referenceHeight"]), now
    stale = cli(project, entry, "run", "--backend", "input-system", "--trajectory", track, *reference_args,
                expected="gesture_frame_stale", save="production-refused-stale-frame.json")
    assert stale.get("jobId") is None and status()["activeJobId"] is None, stale
    assert_no_virtual_pointer(project)
    run = cli(project, "agent-run", "start", "--name", "generic-pointer")
    sid = run["sessionId"]
    common = ("agent-run", "step", "--session-id", sid, "--why", "记录玩家输入和场景反应")
    snapshot = cli(project, *common, "--", "snapshot")
    ready = focus()
    assert snapshot["referenceScreen"] == {"width": ready["referenceWidth"], "height": ready["referenceHeight"]}, ready
    before = until(player, lambda p: p and not p.get("pressed") and not p.get("virtualPresent"),
                   "initial pointer released")
    success = cli(project, *common, "--frame", Path(snapshot["path"]).name, "--", entry, "run",
                  "--backend", "input-system", "--trajectory", track, save="production-gesture.json")
    assert success["inputDispatched"] and success["released"] and success["auditAvailable"], success
    evidence = until(player, lambda p: p.get("up") == before["up"] + 1 and not p.get("pressed") and not p.get("virtualPresent"),
                     "player saw normal release and device was removed")
    assert evidence["down"] - before["down"] == 1 and evidence["moved"] - before["moved"] >= 3, (before, evidence)
    assert abs(evidence["targetChange"] - before["targetChange"]) > .25, (before, evidence)
    # A tool receipt is not a scene assertion. Verify independently and preserve the explicit distinction.
    write_json(project / "scene-after-gesture.json", evidence)
    finish = cli(project, "agent-run", "finish", "--session-id", sid, expected="agent_run_unverified")
    assert finish["status"] == "unverified", finish
    indexed = cli(project, "runs", "show", f"agent:{sid}")["record"]
    assert indexed["steps"][-1]["gesture"]["released"] is True and indexed["steps"][-1]["screenshot"], indexed

    def start_long(kind):
        info = focus()
        path = trajectory(info, kind, duration=2300)
        token = cli(project, "snapshot")["gestureFrameToken"]
        accepted = cli(project, entry, "run", "--backend", "input-system", "--trajectory", path,
                       "--frame-token", token, "--no-wait")
        j = accepted["jobId"]
        until(player, lambda p: p.get("pressed") is True and p.get("virtualPresent") is True,
              f"{kind} observed down from virtual pointer")
        return j, path, info, token

    def fail_checks(j, expected, label):
        record = until(lambda: job(j), lambda r: r.get("status") in ("failed", "succeeded"), label)
        assert record["status"] == "failed" and record["errorCode"] in expected, record
        assert record["result"]["released"] is True and record["result"]["inputDispatched"], record
        assert status()["activeJobId"] is None
        assert_no_virtual_pointer(project)
        write_json(project / f"production-{label}.json", record)

    j, path, _, token = start_long("cancel")
    cli(project, entry, "run", "--backend", "input-system", "--trajectory", path, "--frame-token", token,
        expected="interaction_busy")
    cli(project, entry, "cancel", "--job-id", j + "-wrong", expected="pointer_job_not_running")
    cli(project, entry, "cancel", "--job-id", j)
    fail_checks(j, {"gesture_cancelled"}, "cancel")
    until(player, lambda p: p.get("virtualPresent") is False and not p.get("pressed", True),
          "no held virtual pointer after cancellation")
    j, _, _, _ = start_long("focus")
    pointer_control(project, "blur")
    fail_checks(j, {"game_view_not_focused", "game_view_application_background"}, "focus-loss")
    j, _, _, _ = start_long("window-switch")
    alternate = sample_alternate_view(project)
    try:
        assert alternate["focusedViewId"] == alternate["alternateViewId"], alternate
        fail_checks(j, {"game_view_not_primary", "gesture_context_changed", "game_view_unavailable"}, "window-switch")
        write_json(project / "production-alternate-window.json", alternate)
    finally:
        close_alternate_view(project)
    j, _, previous, _ = start_long("resize")
    resized = pointer_control_reply(project, "resize", "pointer-resize.txt")
    assert resized != "unsupported", (title, "resize control unavailable")
    fail_checks(j, {"gesture_context_changed", "game_view_unavailable"}, "resize-in-flight")
    requested = tuple(map(int, resized.split("x")))
    assert requested != (previous["referenceWidth"], previous["referenceHeight"]), (previous, requested)
    until(status, lambda r: (r.get("referenceWidth"), r.get("referenceHeight")) == requested,
          "viewport really changed")
    j, _, _, _ = start_long("stall")
    assert pointer_control_reply(project, "stall", "pointer-stall.txt") == "stalled"
    fail_checks(j, {"job_timeout", "gesture_frame_stalled"}, "stall")
    j, _, _, _ = start_long("exit")
    cli(project, "stop")
    fail_checks(j, {"gesture_play_mode_ended", "not_in_play_mode"}, "exit-play-mode")
    print(f"{title}: player moved, audit retained, wrong size/backend refused, "
          "cancel/focus/window switch/resize/stall/exit released", flush=True)


def verify_watch(project):
    command = [sys.executable, "-m", "unityctl.cli", "--project", str(project)]
    watcher = subprocess.Popen([*command, "watch"], stdout=subprocess.PIPE, text=True)
    try:
        startup = json.loads(watcher.stdout.readline())
        url = startup["url"]
        fixed_url = None
        fixed_id = None
        for expected in ("passed", "failed"):
            steps = [
                {"action": "open-scene", "scene": "Assets/Scenes/UiReview.unity"},
                {"action": "play"},
                {"action": "screenshot", "id": "before-click"},
                {"action": "click", "id": "open-dialog", "path": "ReviewCanvas/Open"},
                {"action": "assert", "id": "check-focus", "gameplay": {
                    "command": FOCUS, "equals": "confirm" if expected == "passed" else "impossible",
                }},
                {"action": "screenshot", "id": "after-click"},
                {"action": "stop"},
            ]
            scenario = project / f"watch-{expected}.json"
            write_json(scenario, {"name": f"watch-{expected}", "steps": steps})
            with (project / f"watch-{expected}-cli.json").open("w") as out:
                run = subprocess.Popen(
                    [*command, "scenario", "run", str(scenario), "--observe"],
                    stdout=out, stderr=subprocess.STDOUT,
                )
                try:
                    observed_live = False
                    observed_live_marker = False
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        with urlopen(url + "state", timeout=4) as response:
                            state = json.load(response)
                        events = state["events"]
                        this_run = events and events[0].get("name") == f"watch-{expected}"
                        if this_run and state["sessionId"] != fixed_id:
                            previous_url, previous_id = fixed_url, fixed_id
                            fixed_id = state["sessionId"]
                            fixed_url = startup["sessionUrlTemplate"].replace("{sessionId}", quote(fixed_id, safe=""))
                            if previous_url:
                                with urlopen(previous_url + "state", timeout=4) as response:
                                    assert json.load(response)["sessionId"] == previous_id
                        if this_run:
                            with urlopen(fixed_url + "state", timeout=4) as response:
                                state = json.load(response)
                            assert state["scope"] == "session" and state["sessionId"] == fixed_id, state
                            events = state["events"]
                        if this_run and state["status"] == "running" and run.poll() is None:
                            observed_live |= any(row["type"] == "step-started" for row in events)
                            observed_live_marker |= any(row.get("marker") for row in events)
                        if this_run and state["status"] in {"passed", "failed", "interrupted"}:
                            break
                        time.sleep(.08)
                    else:
                        raise TimeoutError(f"watch did not show a final status: {state}")
                    assert run.wait(timeout=15) == (0 if expected == "passed" else 1)
                    assert observed_live and observed_live_marker, events
                    assert state["status"] == expected, state
                    marker = next(row for row in events if row.get("marker"))
                    assert marker["id"] == "open-dialog", marker
                    assert all(abs(marker["marker"][axis] - .5) < .02 for axis in ("x", "y")), marker
                    frame = next(row for row in reversed(events) if row.get("frame"))
                    assert frame["id"] == ("after-click" if expected == "passed" else "check-focus"), frame
                    if expected == "failed":
                        assert frame["status"] == "failed", frame
                    frame_url = fixed_url + f"frame/{quote(state['sessionId'])}/{quote(frame['frame'])}"
                    with urlopen(frame_url, timeout=4) as response:
                        assert response.read(8) == b"\x89PNG\r\n\x1a\n"
                    write_json(project / f"watch-{expected}-evidence.json", {
                        "observedRunningBeforeExit": observed_live,
                        "observedClickMarkerBeforeExit": observed_live_marker,
                        "state": state,
                    })
                    print(f"watch-{expected}: fixed session, live steps, click marker and saved frame verified", flush=True)
                finally:
                    terminate(run)
    finally:
        terminate(watcher)


def verify_agent_watch(project):
    # CI uses the known center of the synthetic demo, not a vision model.
    command = [sys.executable, "-m", "unityctl.cli", "--project", str(project)]
    run = cli(project, "agent-run", "start", "--name", "agent-delivery", "--record-console")
    session_id = run["sessionId"]
    assert run["consoleCapture"]["state"] == "collecting", run
    watcher = subprocess.Popen([*command, "watch", "--session-id", session_id],
                               stdout=subprocess.PIPE, text=True)
    try:
        url = json.loads(watcher.stdout.readline())["url"]

        def step(why, *command, options=(), expected="ok"):
            return cli(project, "agent-run", "step", "--session-id", session_id, "--why", why,
                       *options, "--", *command, expected=expected)

        step("进入合成弹窗场景", "play")
        shot = step("保留点击前画面", "snapshot", "--max-long-edge", "640")
        reference = shot["referenceScreen"]
        click_options = ("--frame", Path(shot["path"]).name)
        click_args = ("click-at", "--x", shot["width"] / 2, "--y", shot["height"] / 2,
                      "--image-width", shot["width"], "--image-height", shot["height"],
                      "--reference-width", reference["width"], "--reference-height", reference["height"])
        assert step("测试合成场景已知按钮落点", *click_args, options=click_options)["clicked"] == "ReviewCanvas/Open"
        step("旧帧不能用于重放", *click_args, options=click_options, expected="agent_run_unavailable")
        step("保留弹窗出现后的画面", "snapshot", "--max-long-edge", "640")
        check = step("核对焦点探针", "gameplay", "invoke", FOCUS, options=("--expect", 'result="confirm"'))
        assert check["verification"]["actual"] == "confirm" and check["verification"]["passed"]
        with urlopen(url + "state", timeout=5) as response:
            live = json.load(response)
        assert live["sessionId"] == session_id and live["status"] == "running", live
        assert live["editor"]["state"] == "playing", live
        click_event = next(row for row in live["events"] if row.get("marker"))
        assert click_event["why"] == "测试合成场景已知按钮落点", click_event
        assert click_event["command"].startswith("unityctl click-at "), click_event
        assert click_event["marker"] == {"x": .5, "y": .5}, click_event
        assert any(row.get("verification", {}).get("passed") for row in live["events"]), live
        with urlopen(url + f"frame/{quote(session_id)}/{quote(click_event['frame'])}", timeout=5) as response:
            assert response.read(8) == b"\x89PNG\r\n\x1a\n"
        write_json(project / "agent-watch-live-evidence.json", live)
        step("退出演示 Play Mode", "stop")
        finish = cli(project, "agent-run", "finish", "--session-id", session_id)
        assert finish["status"] == "passed" and finish["consoleCapture"]["state"] == "recorded", finish
        record = cli(project, "runs", "show", f"agent:{session_id}", save="unified-agent.json")["record"]
        assert len(record["steps"]) == 6 and record["status"] == "passed", record
        assert any(row.get("verification", {}).get("actual") == "confirm" for row in record["steps"])
        assert any(row.get("marker") and Path(row["screenshot"]).is_file() for row in record["steps"])
        assert record["consoleCapture"]["available"] and "capture" in record["timing"]["measuredMsByClass"], record
        print("agent-delivery: live intent, actual command, click marker and verification; history preserved", flush=True)
    finally:
        terminate(watcher)


def verify_live_model(project):
    cli(project, "play", "--session", "midscene-model")
    node_script = ROOT / "examples/midscene-game-view/model-acceptance.mjs"
    unityctl = Path(sys.executable).with_name("unityctl")
    # Keep reports and cache local to this synthetic run; never archive this suite in ordinary CI.
    environment = {**os.environ, "MIDSCENE_RUN_DIR": str(project / "midscene_run")}
    try:
        with (project / "model-acceptance.log").open("w", encoding="utf-8") as out:
            result = subprocess.run(
                ["node", str(node_script), str(project), str(unityctl), "--allow-model-requests"],
                cwd=project, env=environment, stdout=out, stderr=subprocess.STDOUT, timeout=180, check=False,
            )
    finally:
        cli(project, "stop", "--latest", save="model-stop.json")
    if result.returncode != 0:
        raise RuntimeError("Midscene 验收失败；请在本机查看 model-acceptance.log")
    [item] = cli(project, "runs", "list", "--kind", "midscene")["runs"]
    record = cli(project, "runs", "show", item["key"])["record"]
    assert record["status"] == "passed" and any(item["kind"] == "html" for item in record["artifacts"]), record
    print("Midscene model: tap, positive assertion and expected negative verified", flush=True)


def verify_offline_record(project):
    cli(project, "play", "--session", "midscene-offline-record")
    node_script = ROOT / "examples/midscene-game-view/offline-record-fixture.mjs"
    try:
        subprocess.run(
            ["node", str(node_script), str(project), str(Path(sys.executable).with_name("unityctl"))],
            cwd=project, timeout=30, check=True,
        )
    finally:
        cli(project, "stop", "--latest", save="offline-stop.json")


def verify_run_index(work, unity, upm=None):
    project = run_visual(work / "records", unity, 1280, 720, records=True, upm=upm)
    run_utf(work, unity, project=project)
    listing = cli(project, "runs", "list", "--limit", 20, save="unified-list.json")
    assert {item["kind"] for item in listing["runs"]} == {"agent", "scenario", "utf", "midscene"}, listing
    expected = {
        "scenario": {"report", "log", "screenshot"},
        "utf": {"report", "log", "nunit"},
        "midscene": {"html", "log", "screenshot"},
    }
    for kind, artifacts in expected.items():
        item = next(row for row in listing["runs"] if row["kind"] == kind and row["status"] == "failed")
        record = cli(project, "runs", "show", item["key"], save=f"unified-{kind}.json")["record"]
        assert record["status"] == "failed" and record["failures"], record
        assert artifacts <= {entry["kind"] for entry in record["artifacts"]}, record
        if kind != "utf":
            assert Path(record["failures"][0]["screenshot"]).is_file(), record
    print("Combined run index: Agent, Scenario, UTF and Midscene local evidence", flush=True)


def run_state_routes(base, unity, kind, upm=None, *, compare_agent=False):
    """Actual Game View + scoped UGUI fixture, no accounts, no model or adapter."""
    from unityctl import __version__
    from unityctl.client import BridgeClient
    from unityctl.discovery import discover
    from unityctl.convergence import poll_until

    probe_prefix = "UnityRunBridge.Smoke.RouteFixture."
    project = project_at(base, kind, {"com.mk.unity-agent-bridge": f"file:{upm or BRIDGE}",
                                      "com.unity.ugui": "1.0.0"})
    for folder in ("Assets/Editor", "Assets/Scenes", "Regression"):
        (project / folder).mkdir()
    for name in ("PrepareGameView.cs", "PrepareRouteFixture.cs"):
        shutil.copyfile(FIXTURES / name, project / "Assets/Editor" / name)
    shutil.copyfile(FIXTURES / "RouteFixture.cs", project / "Assets/RouteFixture.cs")
    shutil.copyfile(ROOT / "examples/verification/ui/UiReviewDemo.cs", project / "Assets/UiReviewDemo.cs")
    (project / "game-view-size.txt").write_text("640x360")
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        write_json(project / ".unity-agent/config.json", {
            "version": 1, "unityVersion": "2022.3.62f2", "bridge": {"preferredPort": port.getsockname()[1]},
            **({"capture": {"screenshot": {"enabled": True, "allowAgentRequest": True,
                                         "agentImageAccess": "allow", "maxPerSession": 120}}} if compare_agent else {}),
            "gameplay": {"enabled": True, "whitelist": [probe_prefix + "Setup"],
                         "routeProbes": [probe_prefix + probe for probe in
                                         ("WindowOpen", "Level", "Visit", "BrokenRead", "SlowRead")]},
        })
    write_json(project / ".unity-agent/config.local.json", {"unityExecutablePath": str(unity)})
    editor = subprocess.Popen([str(unity), "-projectPath", str(project), "-logFile", str(project / "editor.log"),
                               "-executeMethod", "PrepareRouteFixture.Setup"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    watcher = None
    path = "Assets/Scenes/Routes.unity"
    root = "RouteCanvas/Panel"

    def ui(action, name, target, **checks):
        step = {"action": action, "id": name, "ui": {"path": f"RouteCanvas/{target}", "scene": "Routes", **checks}}
        if action == "wait-for":
            step["timeoutSeconds"] = 4
        return step

    def branch(branch_id, *steps):
        branch_file = f"Regression/{branch_id}.json"
        write_json(project / branch_file, {"name": branch_id, "steps": steps})
        return branch_file

    def rule(name, routes, facts, age=5000):
        filename = f"Regression/{name}.json"
        write_json(project / filename, {"schemaVersion": 1, "name": name, "maxAgeMs": age,
                                        "facts": facts, "routes": routes})
        return filename

    def fact(kind, method, **extra):
        return {"type": kind, "probe": probe_prefix + method, **extra}

    def when(key, op, value):
        return {"fact": key, "op": op, "value": value}

    def route(id_, file, *predicates):
        return {"id": id_, "scenario": file, "when": list(predicates)}

    def watch_state():
        with urlopen(watch_url + "state", timeout=3) as response:
            return json.load(response)

    cases = []
    samples = []
    try:
        wait_for_editor(project, editor, kind)
        doctor = cli(project, "doctor", "--scenario-routes", save="doctor-routes.json")
        if upm:
            versions = doctor["versions"]
            assert versions["cliVersion"] == versions["loadedBridgeVersion"] == __version__, versions
            assert versions["declaredUpmReference"] == f"file:{upm}", versions
        cli(project, "ui-index", "sync", "--root", "Assets/Menu")
        target, = cli(project, "ui-index", "find", "--root", "Assets/Menu", "Entry")["controls"]
        cli(project, "ui-index", "bind", target["id"], "--root", "Assets/Menu", "--scene", path,
            "--instance-root", root)
        indexed = {"action": "indexed-click", "id": "continue", "root": "Assets/Menu", "scene": path,
                   "controlId": target["id"], "instanceRoot": root}
        result = ui("assert", "confirmed-visible", "Result", activeInHierarchy=True)
        shot = {"action": "screenshot", "id": "final", "expectedSize": {"width": 640, "height": 360}}
        pre = ui("assert", "entry-enabled", "Panel/Entry", interactable=True)
        event_entry = branch("eligible", pre, indexed, result, shot)
        enter = [pre, indexed, result, shot]
        first = branch("first", ui("assert", "welcome-visible", "First", activeInHierarchy=True), *enter)
        repeat = branch("repeat", ui("assert", "return-visible", "Repeat", activeInHierarchy=True), *enter)
        command = [sys.executable, "-m", "unityctl.cli", "--project", str(project)]
        info = discover(project)
        client = BridgeClient(info.base_url, info.token)
        assert client.post("play")["ok"], "Do not create a competing session just to enter Play Mode"
        playing = poll_until(project, lambda status: status.get("editorState") == "playing", 25,
                             poll_interval=.1, initial_info=info)
        client = BridgeClient(playing.info.base_url, playing.info.token)

        def setup(state):
            return client.gameplay_invoke(probe_prefix + "Setup", {"state": state})["result"]

        def check_run(name, filename, state, *, selected=None, code=None, stop=None, callbacks=0, failure=None):
            setup(state)
            reply = cli(project, "scenario", "run-routes", filename, "--session", name, save=f"{name}.json",
                        expected="scenario_failed" if code or stop or failure else "ok")
            scenario = reply["scenario"]
            decision = scenario["routing"]["decision"]
            assert decision["branchId"] == selected, (name, reply)
            assert decision["status"] == (code or "selected"), (name, decision)
            assert setup("count") == callbacks, (name, callbacks, reply)
            assert not decision["facts"] or all("value" not in observation
                                               for observation in decision["facts"]), decision
            assert scenario["status"] == ("failed" if code or stop or failure else "passed"), reply
            if scenario["status"] == "failed":
                assert reply["summary"]["status"] == "failed", reply
            if code:
                assert scenario["steps"] == [] and "recheck" not in scenario["routing"], scenario
            if stop:
                assert scenario["routing"]["recheck"]["code"] == stop, scenario
            if failure:
                step = next(step for step in scenario["steps"] if step["status"] == "failed")
                assert (step["evidence"] or {}).get("code", step["failureType"]) == failure, step
                assert Path(step["evidence"]["screenshotPath"]).is_file(), step
            record = cli(project, "runs", "show", f"scenario:{reply['sessionId']}")["record"]
            assert record["status"] == scenario["status"] and record["routing"] == scenario["routing"], record
            cases.append({"name": name, "branch": selected, "decision": decision["status"], "recheck": stop,
                          "expectedFailure": failure, "callbacks": callbacks,
                          "sessionId": reply["sessionId"], "status": scenario["status"]})

        if kind == "event":
            facts = {"open": fact("boolean", "WindowOpen"), "level": fact("number", "Level")}
            rules = [
                route("eligible", event_entry, when("open", "eq", True), when("level", "ge", 10)),
                route("locked", branch("locked", ui("assert", "lock-visible", "Locked", activeInHierarchy=True),
                                       ui("assert", "entry-locked", "Panel/Entry", interactable=False)),
                      when("open", "eq", True), when("level", "lt", 10)),
                route("closed", branch("closed", ui("assert", "closed-visible", "Closed", activeInHierarchy=True),
                                       ui("assert", "entry-closed", "Panel/Entry", interactable=False)),
                      when("open", "eq", False)),
            ]
            filename = rule("limited-event", rules, facts)
            cli(project, "scenario", "validate-routes", filename)
            setup("open")
            preview = cli(project, "scenario", "preview-routes", filename, save="preview.json")
            assert preview["routing"]["decision"]["branchId"] == "eligible"
            assert not client.get_session_status()["hasActiveSession"] and setup("count") == 0
            check_run("event-at-threshold", filename, "open", selected="eligible", callbacks=1)
            check_run("event-below-threshold", filename, "locked", selected="locked")
            check_run("event-closed", filename, "closed", selected="closed")
            check_run("event-wrongly-disabled", filename, "disabled", selected="eligible", failure="assertion_failed")
            check_run("event-unrelated-overlay", filename, "covered", selected="eligible", failure="occluded")
            check_run("conflicting-rules", rule("conflict", [rules[0], {**rules[0], "id": "also-eligible"}], facts),
                      "open", code="ambiguous")
            check_run("no-rule", rule("no-rule", rules[:1], facts), "locked", code="no_match")
            check_run("probe-error", rule("broken-read", rules, {**facts, "level": fact("number", "BrokenRead")}),
                      "open", code="unverified")
            check_run("unapproved-fact", rule("unapproved", rules, {**facts, "level": fact("number", "Setup")}),
                      "open", code="unverified")
            expired = rule("expired", rules, {**facts, "level": fact("number", "SlowRead")}, age=100)
            check_run("stale-fact", expired, "open", code="unverified")

            gated = branch("gated", ui("wait-for", "await-clock", "Ready", activeInHierarchy=True), *enter)
            gate_file = rule("clock-boundary", [{**rules[0], "scenario": gated}, *rules[1:]], facts)
            watcher = subprocess.Popen([*command, "watch"], stdout=subprocess.PIPE, text=True)
            watch_url = json.loads(watcher.stdout.readline())["url"]
            setup("gate")
            with (project / "clock-boundary-result.json").open("w") as output:
                process = subprocess.Popen([*command, "scenario", "run-routes", gate_file, "--session", "clock-boundary"],
                                           stdout=output, stderr=subprocess.STDOUT, text=True)
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and process.poll() is None:
                        live = watch_state()
                        if (live["status"] == "running" and any(row.get("id") == "await-clock" for row in live["events"])):
                            break
                        time.sleep(.04)
                    else:
                        raise AssertionError("Watch did not expose the live routing decision")
                    live_decision, = [row for row in live["events"] if row["type"] == "route-selected"]
                    assert live_decision["routing"]["branchId"] == "eligible"
                    assert setup("advance-clock") == 0
                    assert process.wait(timeout=15) == 1
                finally:
                    terminate(process)
            boundary = json.loads((project / "clock-boundary-result.json").read_text())
            code = boundary["scenario"]["routing"]["recheck"]["code"]
            assert code == "facts_changed" and setup("count") == 0, boundary
            replay = watch_state()
            assert replay["status"] == "failed" and any(row["type"] == "route-rechecked" for row in replay["events"])
            frame = next(row for row in reversed(replay["events"]) if row.get("frame"))
            with urlopen(watch_url + f"frame/{replay['sessionId']}/{quote(frame['frame'])}", timeout=4) as response:
                assert response.read(8) == b"\x89PNG\r\n\x1a\n"
            write_json(project / "watch-evidence.json", {"live": live, "replay": replay})
            cases.append({"name": "clock-boundary", "branch": "eligible", "decision": "selected",
                          "recheck": code, "callbacks": 0, "status": "failed", "sessionId": replay["sessionId"]})
            fixed_branch, seed = event_entry, "open"
        else:
            facts = {"visit": fact("enum", "Visit", values=["first", "repeat"])}
            filename = rule("visit-popup", [route("first", first, when("visit", "eq", "first")),
                                           route("repeat", repeat, when("visit", "eq", "repeat"))], facts)
            check_run("popup-first", filename, "open", selected="first", callbacks=1)
            check_run("popup-repeat", filename, "repeat", selected="repeat", callbacks=1)
            check_run("popup-missing", filename, "missing-popup", selected="first", callbacks=1, failure="assertion_failed")
            fixed_branch, seed = repeat, "repeat"

        if compare_agent:
            if kind == "event":
                perf_scenario = branch("perf-loaded", ui("wait-for", "loaded", "Panel/Entry", interactable=True), *enter)
                routefile = rule("perf-loaded-rule", [{**rules[0], "scenario": perf_scenario}, *rules[1:]], facts)
                seed = "delayed-open"
            else:
                routefile = filename

            def speed_sample(pair, mode):
                setup(seed)
                start = time.perf_counter_ns()
                if mode == "scenario":
                    run = cli(project, "scenario", "run-routes", routefile, "--observe-frames", "keyframes",
                              "--session", f"speed-{mode}-{pair}")
                    assert run["scenario"]["status"] == "passed", run
                else:
                    run = cli(project, "agent-run", "start", "--name", f"speed-{mode}-{pair}")

                    def step(*argv, options=()):
                        return cli(project, "agent-run", "step", "--session-id", run["sessionId"],
                                   "--why", "合成场景逐步操作对照", *options, "--", *argv)

                    # Deterministic Agent-style baseline; no fabricated model wait or model use.
                    if kind == "popup":
                        step("hierarchy", "inspect", "RouteCanvas/Repeat", "--scene", "Routes",
                             options=("--expect", "node.activeInHierarchy=true"))
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        state = step("hierarchy", "inspect", "RouteCanvas/Panel/Entry", "--scene", "Routes")
                        if state["node"]["interactable"]:
                            break
                        time.sleep(.1)
                    else:
                        raise AssertionError((kind, "known entry did not become ready"))
                    before = step("snapshot")
                    rw, rh = before["referenceScreen"]["width"], before["referenceScreen"]["height"]
                    iw, ih = before["width"], before["height"]
                    step("click-at", "--x", iw / 2, "--y", ih / 2, "--image-width", iw, "--image-height", ih,
                         "--reference-width", rw, "--reference-height", rh,
                         options=("--frame", Path(before["path"]).name))
                    step("hierarchy", "inspect", "RouteCanvas/Result", "--scene", "Routes",
                         options=("--expect", "node.activeInHierarchy=true"))
                    step("snapshot")
                    assert cli(project, "agent-run", "finish", "--session-id", run["sessionId"])["status"] == "passed"
                wall = (time.perf_counter_ns() - start) / 1_000_000
                assert setup("count") == 1, (kind, mode, pair, run)
                pictures = list((Path(run["sessionPath"]) / "artifacts").glob("*.png"))
                assert len(pictures) == (1 if mode == "scenario" else 2), (kind, mode, pictures)
                return {"mode": mode, "pair": pair, "wallMs": wall, "screenshots": len(pictures),
                        "sessionId": run["sessionId"], "modelCalls": 0}

            setup("covered" if kind == "event" else "missing-popup")
            negative = cli(project, "scenario", "run-routes", routefile, "--observe-frames", "keyframes",
                           "--session", "speed-negative", expected="scenario_failed")
            assert negative["scenario"]["status"] == "failed"
            negative_steps = [row for row in negative["scenario"]["steps"] if row["status"] == "failed"]
            assert negative_steps and Path(negative_steps[0]["evidence"]["screenshotPath"]).is_file(), negative
            for pair in range(21):
                for mode in (("agent", "scenario") if pair % 2 == 0 else ("scenario", "agent")):
                    samples.append(speed_sample(pair, mode))
            results = {}
            for mode in ("agent", "scenario"):
                rows = [row for row in samples if row["mode"] == mode and row["pair"] > 0]
                times = sorted(row["wallMs"] for row in rows)
                results[mode] = {"n": len(times), "p50Ms": round(statistics.median(times), 2),
                                 "p95Ms": round(times[math.ceil(len(times) * .95) - 1], 2),
                                 "screenshots": sum(row["screenshots"] for row in rows), "modelCalls": 0}
            reduction = round(100 * (1 - results["scenario"]["p50Ms"] / results["agent"]["p50Ms"]), 2)
            write_json(project / "agent-speed.json", {"fixture": kind, "samples": samples, "summary": results,
                       "p50ReductionPercent": reduction, "meetsP50Target": reduction >= 30.0,
                       "negativeFalsePasses": 0, "negativeRun": negative["sessionId"]})
            print(f"{kind}: Agent / Scenario 20 pairs, p50 reduction {reduction}% ({project / 'agent-speed.json'})",
                  flush=True)
            return

        fixed = ("scenario", "run", project / fixed_branch, "--observe")
        routed = ("scenario", "run-routes", filename)

        def sample(mode, pair):
            setup(seed)
            times = []
            reply = cli(project, *(fixed if mode == "fixed" else routed), "--session", f"perf-{pair:02}-{mode}",
                        metrics=times)
            assert setup("count") == 1 and reply["scenario"]["status"] == "passed", reply
            run = Path(reply["sessionPath"])
            rows = [json.loads(line) for line in (run / "run-events.jsonl").read_text().splitlines()]
            files = list((run / "artifacts").glob("*.png"))
            assert len(files) == 2, (mode, files, rows)
            timings = {step["action"]: step["durationMs"] for step in reply["scenario"]["steps"]}
            observed_ms = next(row["screenshotMs"] for row in rows if row["type"] == "step-frame")
            routing = reply["scenario"].get("routing", {})
            if routing:
                assert routing["recheck"]["code"] == "rechecked", routing
            samples.append({"pair": pair, "mode": mode, "wallMs": times[0]["millis"], "screenshots": len(files),
                            "screenshotMs": observed_ms + timings["screenshot"], "stepDurationMs": timings,
                            "decisionReadMs": (routing.get("decision") or {}).get("readMs"),
                            "recheckReadMs": (routing.get("recheck") or {}).get("readMs"),
                            "modelCalls": 0, "refused": 0, "correctCallbacks": 1, "sessionId": reply["sessionId"]})

        for pair in range(21):  # first pair warms both paths, 20 retained, alternating order to reduce drift
            for mode in (("fixed", "routed") if pair % 2 == 0 else ("routed", "fixed")):
                sample(mode, pair)
        assert len(samples) == 42 and client.get_status()["editorState"] == "playing"
        summaries = {}
        for mode in ("fixed", "routed"):
            retained = [row for row in samples if row["mode"] == mode and row["pair"]]
            wall = sorted(row["wallMs"] for row in retained)
            summaries[mode] = {"n": len(wall), "p50Ms": round((wall[9] + wall[10]) / 2, 1),
                               "p95Ms": round(wall[math.ceil(.95 * len(wall)) - 1], 1),
                               "screenshots": sum(row["screenshots"] for row in retained), "modelCalls": 0,
                               "refused": sum(row["refused"] for row in retained)}
        overhead = round(summaries["routed"]["p50Ms"] - summaries["fixed"]["p50Ms"], 1)
        write_json(project / "routing-benchmark.json", {"unity": info.unity_version, "layout": "640x360",
                   "cases": cases, "samples": samples, "summary": summaries, "extraP50Ms": overhead,
                   "p50WithinBudget": overhead <= 300, "negativeFalsePasses": 0})
        print(f"{kind}: {len(cases)} functional cases, 20 pairs, extra p50 {overhead} ms ({project})", flush=True)
    finally:
        if watcher is not None:
            terminate(watcher)
        terminate(editor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    realtime_groups = {"realtime-vision-p0", "realtime-vision-wire", "realtime-vision-p1",
                       "realtime-vision-p2", "realtime-vision-guards", "realtime-vision-occlusion",
                       "realtime-vision-watch", "realtime-vision-benchmark", "realtime-vision-reload"}
    parser.add_argument("suite", choices=("utf", "visual", "watch", "records", "delivery", "realtime-vision-package-doctor", "model", "locate-baseline", "ui-index", "indexed-click", "indexed-legacy", "indexed-perf", "indexed-scale", "indexed-viewport", "indexed-viewport-baseline", "state-routes", "agent-speed", "pointer-input-probe", "all", *sorted(realtime_groups)))
    parser.add_argument("--allow-model-requests", action="store_true", help="仅用于 model，确认允许发送演示画面")
    parser.add_argument("--upm", type=Path, help="本地 UPM .tgz，供分发、索引和条件路由实测使用")
    parser.add_argument("--expect-realtime-bridge", choices=("available", "missing"),
                        help="分发验收：要求实际加载的 Bridge 提供或不提供实时端点")
    parser.add_argument("--verify-domain-reload", action="store_true",
                        help="在无界面 package-doctor 夹具内验证真实 Edit Mode 域重载与 Bridge 恢复")
    parser.add_argument("--unity", type=Path, default=os.environ.get("UNITY_BIN"))
    parser.add_argument("--output", type=Path, default=ROOT / ".tmp" / "unity-smoke")
    parser.add_argument("--pointer-backend", choices=("queue", "window", "mac-targeted", "input-system", "production"), default="window",
                        help="只用于 pointer-input-probe；显式选择夹具投递路径，不自动回退")
    parser.add_argument("--pointer-input-mode", choices=("legacy", "input-system", "both"), default="legacy")
    parser.add_argument("--verify-game-view-focus", action="store_true",
                        help="在自有夹具验证公开聚焦命令、旧帧拒绝及 Watch 就绪记录")
    parser.add_argument("--pointer-focus-timeout", type=int, default=90,
                        help="正式手势验收等待其专用 Game 页切到前台的秒数（5–600）")
    parser.add_argument("--pointer-macos-launch-services", action="store_true",
                        help="在 macOS 通过桌面 Launch Services 启动自有 Game View 夹具")
    parser.add_argument("--vision-python", type=Path, help="实时控制测试使用已单独安装 OpenCV 的 Python")
    parser.add_argument("--benchmark-trials", type=int, default=50, help="每个夹具每组采集的窗口数；验收至少 50")
    parser.add_argument("--benchmark-offset", type=int, default=0, help="确定性种子偏移，供不重叠的部分试验")
    parser.add_argument("--benchmark-fixture", choices=("both", "camera", "world-object"), default="both",
                        help="排障时仅采集一个夹具；单夹具报告不能通过正式验收")
    args = parser.parse_args()
    if args.verify_game_view_focus and (args.suite != "pointer-input-probe" or args.pointer_backend != "production"
                                       or args.pointer_input_mode == "legacy"):
        parser.error("--verify-game-view-focus requires production pointer-input-probe with Input System")
    if args.suite == "realtime-vision-package-doctor":
        if not args.expect_realtime_bridge or not args.upm or args.upm.suffix != ".tgz" or not args.upm.is_file():
            parser.error("package doctor requires --expect-realtime-bridge and a local --upm .tgz")
    elif args.expect_realtime_bridge:
        parser.error("--expect-realtime-bridge only applies to realtime-vision-package-doctor")
    if args.verify_domain_reload and (args.suite != "realtime-vision-package-doctor" or
                                      args.expect_realtime_bridge != "available"):
        parser.error("--verify-domain-reload requires realtime-vision-package-doctor with available routes")
    if args.benchmark_fixture != "both" and args.suite != "realtime-vision-benchmark":
        parser.error("--benchmark-fixture only applies to realtime-vision-benchmark")
    if args.suite == "realtime-vision-benchmark":
        if not 1 <= args.benchmark_trials <= 200 or not 0 <= args.benchmark_offset <= 4096 - args.benchmark_trials:
            parser.error("benchmark trials must be 1–200 and within the fixed 4096-seed sequence")
        try:
            import cv2  # noqa: F401 - require the current isolated Python to include the detector
        except ImportError:
            parser.error("run the benchmark with the isolated OpenCV Python and PYTHONPATH=src/unityctl")
    if args.suite in {"realtime-vision-p1", "realtime-vision-p2", "realtime-vision-occlusion", "realtime-vision-watch"} and (
        args.vision_python is None or not args.vision_python.is_file()
    ):
        parser.error(f"{args.suite} requires --vision-python in an isolated OpenCV environment")
    if args.suite in {"realtime-vision-p2", "realtime-vision-occlusion", "realtime-vision-watch"} and args.upm:
        if args.upm.suffix != ".tgz" or not args.upm.is_file():
            parser.error("packaged realtime smoke requires --upm pointing to a local .tgz")
    if args.pointer_macos_launch_services and (
        sys.platform != "darwin" or args.suite not in realtime_groups | {"pointer-input-probe"}
    ):
        parser.error("--pointer-macos-launch-services requires a macOS pointer fixture")
    if not 5 <= args.pointer_focus_timeout <= 600:
        parser.error("--pointer-focus-timeout must be between 5 and 600")
    if not __debug__:
        parser.error("run this smoke test without Python optimization (assertions must be active)")
    if args.suite == "model":
        if not args.allow_model_requests:
            parser.error("model requires --allow-model-requests")
        try:
            config = subprocess.run(
                ["node", str(ROOT / "examples/midscene-game-view/model-check.mjs")],
                capture_output=True, text=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            parser.error("无法完成 Midscene 配置检查，请确认 Node.js 可用")
        if config.returncode:
            parser.error(config.stderr.strip() or "Midscene 配置检查失败")
    if args.suite == "delivery" and (not args.upm or args.upm.suffix != ".tgz" or not args.upm.is_file()):
        parser.error("delivery requires --upm pointing to a local .tgz")
    if args.suite == "indexed-legacy" and not args.upm:
        parser.error("indexed-legacy requires a local 0.4.x UPM tarball")
    if args.suite in {"ui-index", "indexed-click", "indexed-legacy", "indexed-perf", "indexed-scale", "indexed-viewport", "indexed-viewport-baseline", "state-routes", "agent-speed", "pointer-input-probe"} and args.upm and (args.upm.suffix != ".tgz" or not args.upm.is_file()):
        parser.error(f"{args.suite} requires --upm pointing to a local .tgz")
    unity = args.unity
    if unity and unity.suffix == ".app":
        unity /= "Contents/MacOS/Unity"
    if not unity or not os.access(unity, os.X_OK):
        parser.error("set UNITY_BIN or pass --unity")
    args.output.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=args.output.resolve()))
    print(f"Evidence directory: {work}", flush=True)
    if args.suite in {"utf", "all"}:
        run_utf(work, unity.resolve())
    if args.suite in {"visual", "all"}:
        for width, height in ((1280, 720), (720, 1280)):
            run_visual(work, unity.resolve(), width, height)
    if args.suite == "locate-baseline":
        adequate_samples = [
            run_visual(work, unity.resolve(), width, height, locate_baseline=True)
            for width, height in ((640, 360), (360, 640))
        ]
        assert all(adequate_samples), "insufficient successful samples; see both layout reports"
    if args.suite in {"watch", "all"}:
        run_visual(work / "observe", unity.resolve(), 1280, 720, watch=True)
    if args.suite in {"ui-index", "indexed-legacy"}:
        run_ui_index(work, unity.resolve(), args.upm.resolve() if args.upm else None,
                     expected_legacy=args.suite == "indexed-legacy")
    if args.suite == "indexed-click":
        run_indexed_click(work, unity.resolve(), args.upm.resolve() if args.upm else None)
    if args.suite == "indexed-perf":
        accepted = []
        for width, height in ((640, 360), (360, 640)):
            accepted.append(run_indexed_click(work / f"{width}x{height}", unity.resolve(),
                                              args.upm.resolve() if args.upm else None,
                                              layout=(width, height), benchmark=True))
        assert all(accepted), "too few successful samples; see both layout reports"
    if args.suite in {"indexed-viewport", "indexed-viewport-baseline"}:
        run_indexed_viewport(work, unity.resolve(), args.upm.resolve() if args.upm else None,
                             baseline=args.suite == "indexed-viewport-baseline")
    if args.suite == "indexed-scale":
        run_index_scale(work, unity.resolve(), args.upm.resolve() if args.upm else None)
    if args.suite in {"state-routes", "agent-speed"}:
        for fixture in ("event", "popup"):
            run_state_routes(work, unity.resolve(), fixture, args.upm.resolve() if args.upm else None,
                             compare_agent=args.suite == "agent-speed")
    if args.suite == "realtime-vision-p1":
        run_pointer_input_probe(work, unity.resolve(), rotate_camera=False,
                                backend="production", input_mode="both", focus_timeout=args.pointer_focus_timeout,
                                realtime="action", mac_launch_services=args.pointer_macos_launch_services,
                                vision_python=args.vision_python.absolute())
    if args.suite in {"realtime-vision-p2", "realtime-vision-occlusion", "realtime-vision-watch"}:
        mode = {"realtime-vision-p2": "track", "realtime-vision-occlusion": "occlusion",
                "realtime-vision-watch": "watch"}[args.suite]
        layouts = ((False, "input-system"), (True, "both")) if mode != "occlusion" else ((False, "both"),)
        outcomes = []
        for rotate_camera, input_mode in layouts:
            try:
                run_pointer_input_probe(work, unity.resolve(), rotate_camera=rotate_camera,
                                        backend="production", input_mode=input_mode,
                                        upm=args.upm.resolve() if args.upm else None,
                                        focus_timeout=args.pointer_focus_timeout,
                                        realtime=mode,
                                        mac_launch_services=args.pointer_macos_launch_services,
                                        vision_python=args.vision_python.absolute())
            except (AssertionError, RuntimeError) as failure:
                outcomes.append(("camera" if rotate_camera else "world-object", str(failure)))
        assert not outcomes, outcomes
    if args.suite == "realtime-vision-guards":
        run_pointer_input_probe(work, unity.resolve(), rotate_camera=False,
                                backend="production", input_mode="both",
                                focus_timeout=args.pointer_focus_timeout, realtime="guards",
                                mac_launch_services=args.pointer_macos_launch_services)
    if args.suite == "realtime-vision-reload":
        run_pointer_input_probe(work, unity.resolve(), rotate_camera=False,
                                backend="production", input_mode="input-system",
                                focus_timeout=args.pointer_focus_timeout, realtime="reload",
                                mac_launch_services=args.pointer_macos_launch_services)
    if args.suite == "realtime-vision-benchmark":
        outcomes = []
        fixtures = {"world-object": (False, "input-system"), "camera": (True, "both")}
        selected = tuple(fixtures) if args.benchmark_fixture == "both" else (args.benchmark_fixture,)
        for fixture in selected:
            rotate_camera, input_mode = fixtures[fixture]
            try:
                run_pointer_input_probe(work, unity.resolve(), rotate_camera=rotate_camera,
                                        backend="production", input_mode=input_mode, upm=args.upm,
                                        focus_timeout=args.pointer_focus_timeout, realtime="benchmark",
                                        mac_launch_services=args.pointer_macos_launch_services,
                                        benchmark_options={"count": args.benchmark_trials, "offset": args.benchmark_offset})
            except (AssertionError, RuntimeError, OSError) as exc:
                outcomes.append(str(exc))
        runs = [row for fixture in selected
                for row in read_jsonl(work / fixture / "vision-benchmark-trials.jsonl")]
        versions = [json.loads(path.read_text())["unityVersion"]
                    for path in work.glob("*/vision-benchmark-environment.json")]
        evidence = work / "vision-benchmark-evidence.json"
        write_json(evidence, {"schemaVersion": 1, "unityVersion": versions[0] if versions and len(set(versions)) == 1 else None,
                              "foregroundOnRealGameView": not outcomes and bool(runs),
                              "collectionScope": args.benchmark_fixture,
                              "machine": os.uname().machine if hasattr(os, "uname") else sys.platform,
                              "errors": outcomes, "trials": runs})
        command = [sys.executable, str(ROOT / "scripts/report-realtime-vision-benchmark.py"), str(evidence), "--raw-diagnostics",
                   "--output", str(work / "vision-benchmark-summary.json")]
        result = subprocess.run(command, check=False)
        assert result.returncode == 0 and not outcomes, (outcomes, evidence)
    if args.suite in {"realtime-vision-p0", "realtime-vision-wire"}:
        for rotate_camera in (False, True):
            run_pointer_input_probe(work, unity.resolve(), rotate_camera=rotate_camera,
                                    backend="production", input_mode="both", focus_timeout=args.pointer_focus_timeout,
                                    realtime="wire" if args.suite == "realtime-vision-wire" else "capture",
                                    mac_launch_services=args.pointer_macos_launch_services)
    if args.suite == "pointer-input-probe":
        if args.pointer_backend in ("input-system", "production") and args.pointer_input_mode == "legacy":
            parser.error("input-system backend requires --pointer-input-mode input-system or both")
        unfocused = []
        for rotate_camera in (False, True):
            try:
                run_pointer_input_probe(work, unity.resolve(), rotate_camera=rotate_camera,
                                        backend=args.pointer_backend, input_mode=args.pointer_input_mode,
                                        upm=args.upm.resolve() if args.upm else None,
                                        focus_timeout=args.pointer_focus_timeout,
                                        mac_launch_services=args.pointer_macos_launch_services,
                                        verify_focus=args.verify_game_view_focus)
            except PointerForegroundUnavailable as exc:
                unfocused.append(exc.args[0])
        if unfocused:
            raise PointerForegroundUnavailable(f"No foreground acceptance for {unfocused}; see {work}")
    if args.suite == "records":
        verify_run_index(work, unity.resolve())
    if args.suite == "delivery":
        verify_run_index(work, unity.resolve(), args.upm.resolve())
    if args.suite == "realtime-vision-package-doctor":
        verify_realtime_package_doctor(work, unity.resolve(), args.upm.resolve(), args.expect_realtime_bridge,
                                       reload=args.verify_domain_reload)
    if args.suite == "model":
        run_visual(work / "model", unity.resolve(), 1280, 720, model=True)


if __name__ == "__main__":
    main()
