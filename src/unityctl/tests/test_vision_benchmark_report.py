import json
import runpy
from pathlib import Path

mod = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts" / "report-realtime-vision-benchmark.py"))
summarize = mod["summarize"]


def fixture_rows():
    for fixture in mod["FIXTURES"]:
        for group in mod["GROUPS"]:
            for seed in range(50):
                controlled = group in ("control", "control-watch")
                yield {"fixture": fixture, "group": group, "seed": seed, "status": "hit" if controlled else "not_executed",
                       "frameMatched": controlled, "playerConsumed": controlled, "gameVerified": controlled,
                       "sourceToConsumedMs": 85 if controlled else None, "cueToGameMs": 120 if controlled else None,
                       "playerFrameMs": [16.7, 17.0], "frameWindowMs": 500, "frames": 10,
                       "unexpectedInputs": 0, "residualDevices": 0, "watchFrames": 2 if group == "control-watch" else 0,
                       "watchMatchedFrames": 1 if group == "control-watch" else 0, "watchFrameMismatches": 0,
                       "snapshotAttempted": group == "snapshot", "snapshotWallMs": 510 if group == "snapshot" else None,
                       "resource": {"managedBefore": 10, "managedAfter": 11, "unityBefore": 13, "unityAfter": 14}}


def document(seeds=None):
    return {"unityVersion": "2022.3.62f2", "foregroundOnRealGameView": True,
            "trials": list(fixture_rows()) if seeds is None else seeds}


def test_baseline_read_only_is_not_a_zero_latency_sample():
    report = summarize(document())
    assert report["ok"]
    stream = report["fixtures"]["camera"]["stream"]
    assert stream["counts"]["not_executed"] == 50 and stream["sourceToConsumedMs"]["p95"] is None


def test_missing_rows_and_engine_input_without_game_evidence_fail_the_gate():
    rows = list(fixture_rows())
    rows.pop()
    for row in rows:
        if row["fixture"] == "camera" and row["group"] == "control-watch" and row["seed"] < 5:
            row["gameVerified"] = False
    report = summarize(document(rows))
    assert not report["ok"] and any("insufficient_trials" in issue for issue in report["issues"])
    assert "camera:control-watch:timely_game_response_below_95_percent" in report["issues"]


def test_lost_focus_and_residual_pointer_fail_even_if_p95_is_good():
    rows = list(fixture_rows())
    sample = next(r for r in rows if r["fixture"] == "camera" and r["group"] == "control")
    sample.update(status="unavailable", residualDevices=1, frameMatched=False)
    report = summarize(document(rows))
    assert "camera:control:foreground_lost_or_unavailable" in report["issues"]
    assert "camera:control:cleanup_unverified" in report["issues"]


def test_diagnostic_single_fixture_does_not_pass_even_with_all_of_its_trials():
    rows = [row for row in fixture_rows() if row["fixture"] == "camera"]
    report = summarize({**document(rows), "collectionScope": "camera"})
    assert report["fixtures"]["camera"]["control"]["trials"] == 50
    assert not report["ok"]
    assert all(f"world-object:{group}:insufficient_trials" in report["issues"] for group in mod["GROUPS"])


def test_watch_pictures_alone_do_not_prove_they_match_the_control_source():
    rows = list(fixture_rows())
    watch = [r for r in rows if r["fixture"] == "camera" and r["group"] == "control-watch"]
    del watch[0]["watchMatchedFrames"]
    watch[1]["watchFrameMismatches"] = 1
    report = summarize(document(rows))
    assert "camera:control-watch:watch_frames_unverified" in report["issues"]
    assert report["fixtures"]["camera"]["control-watch"]["watchTrialsVerified"] == 48


def test_raw_diagnostics_keep_clock_domains_and_missing_trials_separate(tmp_path):
    trace = {"terminal": {"reason": "pointer_device_changed", "lastQueuedFrameId": 4, "lastQueuedTick": 1100},
             "watch": {"frames": [{"id": 7}]},
             "polling": {"noFramePolls": 4, "maxNoFramePollMs": 3,
                         "emptyByReason": {"no_new_frame": 1, "control_frame_too_old": 3}},
             "frames": [
                 {"clockHz": 1000, "capturedTick": 1000, "publishedTick": 1050, "servedTick": 1062,
                  "latestRoundTripMs": 3, "detectMs": 2},
                 {"id": 5, "clockHz": 1000, "capturedTick": 1100, "publishedTick": 1090, "detectMs": 4},
             ]}
    base = tmp_path / "camera"
    base.mkdir()
    (base / "one.json").write_text(json.dumps({"trace": trace, "truth": {
        "seed": 1, "clockHz": 1000, "externalMouseEventCount": 2,
        "externalMouseEvents": [{"tick": 1092, "kind": "native", "motion": "no_motion", "x": 25},
                                {"tick": 1220, "kind": "native", "motion": "motion"}],
        "currentMouseTransitions": [{"tick": 1102, "kind": "native"}],
    }}))
    (base / "wrong-seed.json").write_text(json.dumps({"trace": trace, "truth": {"seed": 4}}))
    (tmp_path / "out.json").write_text(json.dumps({"trace": trace, "truth": None}))
    rows = [dict(fixture="camera", group="control-watch", seed=i, raw=raw, status="rejected")
            for i, raw in enumerate(("one.json", "wrong-seed.json", "../out.json"), 1)]
    result = mod["raw_diagnostics"](document(rows), tmp_path)["camera"]["control-watch"]
    assert (result["rawWindows"], result["missingRawWindows"], result["externalMouseEvents"]) == (1, 2, 2)
    assert result["terminalReasons"] == {"pointer_device_changed": 1}
    assert result["emptyPollsByReason"] == {"no_new_frame": 1, "control_frame_too_old": 3}
    (failure,) = result["failureWindows"]
    assert (failure["lastObservedControlFrame"], failure["lastObservedWatchFrame"], failure["lastQueuedFrame"]) == (5, 7, 4)
    assert failure["ownershipNearLastDispatch"] == {
        "externalMouseEvents": [{"offsetMs": -8, "kind": "native", "motion": "no_motion"}],
        "currentMouseTransitions": [{"offsetMs": 2, "kind": "native"}],
    }
    assert result["timings"]["captureToPublishMs"] == {"count": 1, "p50": 50, "p95": 50}
    assert result["timings"]["publishToServeMs"]["p95"] == 12
    assert result["timings"]["detectMs"]["p95"] == 4
    assert result["timings"]["maxNoFramePollMs"]["p95"] == 3
