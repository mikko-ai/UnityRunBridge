import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from unityctl.realtime_vision import LiveFrame

bench = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts" / "realtime_vision_benchmark.py"))


def window():
    return dict(clockHz=1000, cueTick=1000, stopTick=1900, sign=1, width=400, height=300, managedBefore=5,
                managedAfter=6, unityBefore=7, unityAfter=8,
                frames=[dict(id=42, visibleTick=1020, updateTick=1015, frameMs=16.6)])


def actions():
    down = dict(state="down", virtualSource=True, tick=1081, x=99.75, y=149.5, target=0, delta=0)
    return [down, {**down, "tick": 1133, "state": "move", "delta": 7, "target": .2, "x": 107},
            {**down, "tick": 1880, "state": "up"}]


def trace():
    return dict(frames=[dict(visiblePlayerFrame=42, capturedTick=1026)],
                dispatch=[dict(visiblePlayerFrame=42, point=(.25, .5), capturedTick=1026, queuedTick=1080)],
                rejections=[])


def test_matches_exact_frame_and_real_player_coordinates_with_independent_game_response():
    report = bench["associate"](window(), trace(), actions(), "control", 0)
    assert report["status"] == "hit"
    assert report["sourceToConsumedMs"] == 55 and report["cueToGameMs"] == 133
    assert report["frames"] == 1 and report["releaseConsumed"]


def test_rejects_mismatched_input_and_does_not_equate_pointer_down_with_game_play():
    other = actions()
    other[0]["x"] = 130
    report = bench["associate"](window(), trace(), other, "control", 0)
    assert report["status"] == "miss" and report["sourceToConsumedMs"] is None
    no_move = [actions()[0], actions()[-1]]
    assert not bench["associate"](window(), trace(), no_move, "control", 0)["gameVerified"]
    assert bench["associate"](window(), trace(), [], "stream", 0)["status"] == "not_executed"


def test_cue_drawn_inside_same_verified_render_boundary_is_not_a_lost_match():
    same = window()
    same["cueFrame"] = 42
    same["frames"][0]["visibleTick"] = 999  # Repaint timestamp before drawing the short cue.
    assert bench["associate"](same, trace(), actions(), "control", 0)["status"] == "hit"
    same["cueFrame"] = 43
    assert bench["associate"](same, trace(), actions(), "control", 0)["status"] == "miss"


def test_watch_requires_exact_shared_source_and_distinguishes_skips_from_mismatches():
    evidence = trace()
    evidence["frames"][0].update(id=5, epoch=9)
    matching = {"id": 5, "epoch": 9, "playerFrame": 42, "capturedTick": 1026}
    evidence["watch"] = {"frames": [matching, {**matching, "id": 6}, {**matching, "capturedTick": 1029},
                                         {**matching, "id": 7, "playerFrame": 43}], "errors": []}
    assert bench["associate_watch"](window(), evidence) == {
        "watchFrames": 4, "watchMatchedFrames": 1, "watchFrameMismatches": 2, "watchErrors": [],
    }


def test_seed_offsets_and_rotation_do_not_repeat_or_group_all_trials_together():
    seeds = bench["seeds"]
    assert seeds(0, 50)[25:] == seeds(25, 25)
    assert len(set(seeds(0, 50))) == 50
    order = [bench["order"](1, index) for index in range(4)]
    assert len(set(order)) == 4 and all(set(groups) == set(bench["GROUPS"]) for groups in order)


def test_first_window_waits_for_uninterrupted_foreground_without_activating(monkeypatch):
    ready = bench["wait_for_stable_game_view"]
    ticks = [0.0]
    clock = SimpleNamespace(monotonic=lambda: ticks[-1], sleep=lambda _: ticks.append(ticks[-1] + .15))
    monkeypatch.setitem(ready.__globals__, "time", clock)
    requests = []
    states = iter([True, True, False, True, True, True, True])

    def status(route):
        requests.append(route)
        return {"ready": next(states)}

    ready(SimpleNamespace(get=status), 2, stable_seconds=.4)
    assert requests == ["game-view-gesture/status"] * 7
    with pytest.raises(RuntimeError, match="game_view_application_background"):
        ready(SimpleNamespace(get=lambda _: {"ready": False, "reason": "game_view_application_background"}), .5)


def test_trace_records_frame_gaps_and_clock_domains_without_dispatch(monkeypatch, tmp_path):
    live = bench["run_live_window"]
    values = iter(range(100))
    monkeypatch.setattr(live.__globals__["time"], "monotonic", lambda: next(values) / 100)
    monkeypatch.setattr(live.__globals__["time"], "sleep", lambda _: None)
    monkeypatch.setitem(live.__globals__, "visible_frame", lambda _: 52)
    frame = LiveFrame(5, 2, 1000, 1000, 1, 1, 2, 2, bytes(4), "test", 1020, 1030)

    class Stream:
        def latest(self, *, after, for_control):
            assert for_control
            return frame if after == 2 else None

    raw = {"frames": [], "dispatch": [], "rejections": []}
    live(Stream(), None, "stream", .09, 2, raw, tmp_path / "not-created")
    assert raw["dispatch"] == []
    assert raw["polling"]["noFramePolls"] > 0
    (row,) = raw["frames"]
    assert (row["capturedTick"], row["publishedTick"], row["servedTick"]) == (1000, 1020, 1030)
    assert row["skippedFrameIds"] == 2 and row["latestRoundTripMs"] > 0
