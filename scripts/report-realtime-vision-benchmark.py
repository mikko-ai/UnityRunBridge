#!/usr/bin/env python3
"""Aggregate foreground Unity evidence; never turn omitted or unmatched input into a latency sample."""

import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path

FIXTURES = {"world-object", "camera"}
GROUPS = ("snapshot", "stream", "control", "control-watch")


def measure(values):
    ordered = sorted(values)
    if not ordered:
        return {"count": 0, "p50": None, "p95": None}
    return {"count": len(ordered), "p50": statistics.median(ordered),
            "p95": ordered[math.ceil(len(ordered) * .95) - 1]}


def numeric(value):
    return type(value) in (int, float) and 0 <= value <= 8.64e7


def aggregate(rows):
    counts = {key: sum(row.get("status") == key for row in rows) for key in
              ("hit", "miss", "rejected", "not_executed", "unavailable")}
    matched = [row for row in rows if row.get("frameMatched") is True and row.get("playerConsumed") is True
               and numeric(row.get("sourceToConsumedMs"))]
    game = [row for row in rows if row.get("gameVerified") is True and numeric(row.get("cueToGameMs"))]
    decisions = sum(row.get("status") == "hit" and row in matched and row in game
                    and row["sourceToConsumedMs"] <= 150 and row["cueToGameMs"] <= 200 for row in rows)
    measured = [row for row in rows if type(row.get("frames")) is int and row["frames"] >= 0
                and numeric(row.get("frameWindowMs")) and row["frameWindowMs"] > 0]
    window = sum(row["frameWindowMs"] for row in measured)
    expected = all(type(row.get("unexpectedInputs")) is int and row["unexpectedInputs"] == 0
                   and type(row.get("residualDevices")) is int and row["residualDevices"] == 0 for row in rows)
    frames = [value for row in rows for value in row.get("playerFrameMs", []) if numeric(value)]
    rejections = {}
    for row in rows:
        for reason in row.get("rejections", []):
            rejections[reason] = rejections.get(reason, 0) + 1
    resources = [row["resource"] for row in rows if isinstance(row.get("resource"), dict)]
    return {
        "trials": len(rows), "counts": counts, "onTimeGameResponses": decisions,
        "onTimeRate": decisions / len(rows) if rows else None,
        "sourceToConsumedMs": measure(row["sourceToConsumedMs"] for row in matched),
        "cueToGameMs": measure(row["cueToGameMs"] for row in game),
        "playerFrameMs": measure(frames), "measuredFrameWindows": len(measured),
        "totalFrames": sum(row["frames"] for row in measured),
        "effectiveFps": sum(row["frames"] for row in measured) * 1000 / window if window else None,
        "cleanupVerified": bool(rows) and expected,
        "rejectionsByCode": rejections,
        "watchFrames": sum(row.get("watchFrames", 0) for row in rows),
        "watchMatchedFrames": sum(row.get("watchMatchedFrames", 0) for row in rows),
        "watchFrameMismatches": sum(row.get("watchFrameMismatches", 0) for row in rows),
        "watchTrialsVerified": sum(row.get("watchMatchedFrames", 0) > 0
                                   and row.get("watchFrameMismatches") == 0
                                   and not row.get("watchErrors") for row in rows),
        "resourceWindows": len(resources),
        "snapshotAttempts": sum(row.get("snapshotAttempted") is True for row in rows),
        "snapshotWallMs": measure(row["snapshotWallMs"] for row in rows if numeric(row.get("snapshotWallMs"))),
        "readinessWallMs": measure(row["readinessWallMs"] for row in rows if numeric(row.get("readinessWallMs"))),
        "maxSampledManagedBytes": max((max(r["managedBefore"], r["managedAfter"]) for r in resources), default=None),
        "maxSampledUnityAllocatedBytes": max((max(r["unityBefore"], r["unityAfter"]) for r in resources), default=None),
    }


def summarize(document):
    problems, fixtures = [], {}
    if not str(document.get("unityVersion", "")).startswith("2022.3."):
        problems.append("unsupported_or_missing_unity_version")
    if document.get("foregroundOnRealGameView") is not True:
        problems.append("foreground_provenance_missing")
    trials = document["trials"]
    identities = set()
    for row in trials:
        fixture, group, seed = row.get("fixture"), row.get("group"), row.get("seed")
        if fixture not in FIXTURES or group not in GROUPS or type(seed) is not int:
            raise ValueError("记录必须标明自有夹具、基准组和整数种子")
        identity = fixture, group, seed
        if identity in identities:
            raise ValueError(f"重复试验：{identity}")
        identities.add(identity)
    for fixture in sorted(FIXTURES):
        groups = {group: [r for r in trials if r["fixture"] == fixture and r["group"] == group] for group in GROUPS}
        fixtures[fixture] = results = {group: aggregate(rows) for group, rows in groups.items()}
        if len({frozenset(row["seed"] for row in rows) for rows in groups.values()}) != 1:
            problems.append(f"{fixture}:unaligned_trial_seeds")
        baseline_p95 = results["snapshot"]["playerFrameMs"]["p95"]
        for group, report in results.items():
            prefix = f"{fixture}:{group}"
            if report["trials"] < 50:
                problems.append(prefix + ":insufficient_trials")
            if not report["cleanupVerified"]:
                problems.append(prefix + ":cleanup_unverified")
            if report["counts"]["unavailable"]:
                problems.append(prefix + ":foreground_lost_or_unavailable")
            if report["playerFrameMs"]["count"] == 0:
                problems.append(prefix + ":player_frame_metrics_missing")
            if report["resourceWindows"] != report["trials"]:
                problems.append(prefix + ":resource_metrics_missing")
            if group == "stream":
                if report["counts"]["not_executed"] != report["trials"] or report["sourceToConsumedMs"]["count"]:
                    problems.append(prefix + ":observation_only_was_not_read_only")
            if group == "snapshot":
                if report["snapshotAttempts"] != report["trials"] or report["snapshotWallMs"]["count"] != report["trials"]:
                    problems.append(prefix + ":snapshot_attempts_unverified")
                continue
            if report["measuredFrameWindows"] != report["trials"]:
                problems.append(prefix + ":incomplete_frame_windows")
            if report["effectiveFps"] is None or report["effectiveFps"] < 18:
                problems.append(prefix + ":effective_fps_below_18")
            if group.startswith("control"):
                if report["onTimeRate"] is None or report["onTimeRate"] < .95:
                    problems.append(prefix + ":timely_game_response_below_95_percent")
                p95 = report["sourceToConsumedMs"]["p95"]
                if p95 is None or p95 > 150:
                    problems.append(prefix + ":source_to_input_p95_above_150_ms_or_missing")
                observed_p95 = report["playerFrameMs"]["p95"]
                if baseline_p95 is None or observed_p95 is None or observed_p95 > baseline_p95 * 1.10:
                    problems.append(prefix + ":player_frame_p95_regression_above_10_percent_or_missing")
                if group == "control-watch" and report["watchTrialsVerified"] != report["trials"]:
                    problems.append(prefix + ":watch_frames_unverified")
    return {"schemaVersion": 1, "ok": not problems, "issues": problems, "fixtures": fixtures}


def ownership_near_last_dispatch(truth, terminal):
    """Correlate only on Unity's clock; an observed event does not identify its origin."""
    if not truth:
        return None
    hz, last = truth.get("clockHz"), terminal.get("lastQueuedTick")
    if not (type(hz) is int and hz > 0 and type(last) is int and last > 0):
        return None
    result = {}
    for key in ("externalMouseEvents", "currentMouseTransitions"):
        values = truth.get(key)
        if not isinstance(values, list):
            continue
        rows = []
        for value in values:
            if not isinstance(value, dict) or value.get("kind") not in {"native", "other-virtual", "bridge", "none"}:
                continue
            tick = value.get("tick")
            if type(tick) is int and abs(tick - last) <= hz / 10:
                row = {"kind": value["kind"], "offsetMs": round((tick - last) * 1000 / hz, 3)}
                if value.get("motion") in {"motion", "no_motion", "not_in_event"}:
                    row["motion"] = value["motion"]
                rows.append(row)
        result[key] = rows
    return result if result else None


def raw_diagnostics(document, directory):
    """Summarize bounded trace metadata; diagnostics do not alter release gates."""
    directory = directory.resolve()
    findings = {}
    for fixture in sorted(FIXTURES):
        findings[fixture] = {}
        for group in GROUPS:
            rows = [r for r in document["trials"] if r["fixture"] == fixture and r["group"] == group]
            if not rows:
                continue
            raw_windows = ownership_windows = external_events = external_windows = 0
            timings = {key: [] for key in ("captureToPublishMs", "publishToServeMs",
                                          "latestRoundTripMs", "detectMs", "controlRoundTripMs",
                                          "maxNoFramePollMs")}
            endings, empty_reasons = Counter(), Counter()
            failures = []
            fixture_dir = (directory / fixture).resolve()
            for row in rows:
                if not isinstance(row.get("raw"), str):
                    continue
                path = (fixture_dir / row["raw"]).resolve()
                if not fixture_dir.is_relative_to(directory) or not path.is_relative_to(fixture_dir) or not path.is_file():
                    continue
                try:
                    entry = json.loads(path.read_text())
                except (OSError, UnicodeError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                truth, trace = entry.get("truth"), entry.get("trace")
                if not isinstance(trace, dict) or (truth is not None and
                        (not isinstance(truth, dict) or truth.get("seed") != row["seed"])):
                    continue
                raw_windows += 1
                if truth is not None and type(n := truth.get("externalMouseEventCount")) is int and n >= 0:
                    ownership_windows += 1
                    external_events += n
                    external_windows += int(n > 0)
                terminal = trace.get("terminal") or {}
                reason = terminal.get("reason")
                if isinstance(reason, str):
                    endings[reason] += 1
                polling = trace.get("polling") or {}
                empty = polling.get("emptyByReason")
                if isinstance(empty, dict):
                    empty_reasons.update({key: value for key, value in empty.items()
                                          if type(value) is int and value >= 0})
                elif type(polls := polling.get("noFramePolls")) is int and polls > 0:
                    empty_reasons["unreported"] += polls
                no_frame = polling.get("maxNoFramePollMs")
                if numeric(no_frame) and (polling.get("noFramePolls") or 0) > 0:
                    timings["maxNoFramePollMs"].append(no_frame)
                watch_unverified = (group == "control-watch" and
                                    (not row.get("watchMatchedFrames") or row.get("watchFrameMismatches") != 0
                                     or bool(row.get("watchErrors"))))
                if row.get("status") in {"miss", "rejected", "unavailable"} or watch_unverified:
                    observed = trace.get("frames") or [{}]
                    watched = (trace.get("watch") or {}).get("frames") or [{}]
                    dispatched = trace.get("dispatch") or [{}]
                    failures.append({
                        "seed": row["seed"], "status": row["status"], "raw": row["raw"],
                        "lastObservedControlFrame": observed[-1].get("id") or None,
                        "lastObservedWatchFrame": watched[-1].get("id"),
                        "lastQueuedFrame": terminal.get("lastQueuedFrameId") or dispatched[-1].get("frameId"),
                        "terminalReason": reason, "windowReason": row.get("reason"),
                        "rejections": row.get("rejections", []), "emptyByReason": empty,
                        "watchMatchedFrames": row.get("watchMatchedFrames"),
                        "watchUnverified": watch_unverified,
                        "ownershipNearLastDispatch": ownership_near_last_dispatch(truth, terminal),
                    })
                for frame in trace.get("frames", []):
                    hz = frame.get("clockHz")
                    if type(hz) is int and hz > 0:
                        for name, start, end in (
                            ("captureToPublishMs", "capturedTick", "publishedTick"),
                            ("publishToServeMs", "publishedTick", "servedTick"),
                        ):
                            a, b = frame.get(start), frame.get(end)
                            if type(a) is int and type(b) is int and 0 < a <= b:
                                elapsed = 1000 * (b - a) / hz
                                if numeric(elapsed):
                                    timings[name].append(elapsed)
                    for name in ("latestRoundTripMs", "detectMs", "controlRoundTripMs"):
                        if numeric(value := frame.get(name)):
                            timings[name].append(value)
            findings[fixture][group] = {
                "rawWindows": raw_windows, "missingRawWindows": len(rows) - raw_windows,
                "timings": {name: measure(values) for name, values in timings.items()},
                "terminalReasons": dict(endings),
                "emptyPollsByReason": dict(empty_reasons),
                "failureWindows": failures,
                "windowsWithInputProvenance": ownership_windows,
                "windowsWithExternalMouseEvents": external_windows,
                "externalMouseEvents": external_events,
            }
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--raw-diagnostics", action="store_true",
                        help="附加同目录原始记录中的分段时延与输入来源，不改变正式验收结果")
    args = parser.parse_args()
    document = json.loads(args.evidence.read_text())
    result = summarize(document)
    if args.raw_diagnostics:
        result["rawDiagnostics"] = raw_diagnostics(document, args.evidence.parent)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered)
    else:
        print(rendered, end="")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
