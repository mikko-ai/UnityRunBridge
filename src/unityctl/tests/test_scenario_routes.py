import json
from pathlib import Path

import pytest

from unityctl import cli, scenario_routes as routes
from unityctl.client import BridgeClientError, BridgeUnreachableError
from unityctl.scenario import ScenarioContext, ScenarioValidationError, evaluate_condition
from unityctl.watch import read_events

RULE = "route.json"
PROBE = "Project.Test.Level"
CLICK = {"action": "indexed-click", "controlId": "1" * 64,
         "instanceRoot": "Canvas/Panel", "scene": "Assets/Menu.unity"}
ASSERT = {"action": "assert", "ui": {"path": "Canvas/Popup", "scene": "Menu", "activeInHierarchy": True}}


def put(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture
def project(tmp_path):
    for folder in ("Assets", "Packages", "ProjectSettings"):
        (tmp_path / folder).mkdir()
    put(tmp_path / "case.json", {"name": "case", "steps": [CLICK, ASSERT]})
    put(tmp_path / RULE, {
        "schemaVersion": 1, "name": "event",
        "facts": {"level": {"type": "number", "probe": PROBE}},
        "routes": [
            {"id": "ready", "when": [{"fact": "level", "op": "ge", "value": 10}], "scenario": "case.json"},
            {"id": "locked", "when": [{"fact": "level", "op": "lt", "value": 9}], "scenario": "case.json"},
        ],
    })
    return tmp_path


def patch_rule(project, edit):
    path = project / RULE
    data = json.loads(path.read_text())
    edit(data)
    put(path, data)


@pytest.mark.parametrize(("value", "verdict", "branch"), [
    (10, "selected", "ready"), (8, "selected", "locked"), (9, "no_match", None),
    (None, "unverified", None), (True, "unverified", None), ("10", "unverified", None),
    (float("nan"), "unverified", None), (10**100, "unverified", None),
])
def test_select_only_fresh_typed_facts(project, value, verdict, branch):
    plan = routes.load_route_plan(project, RULE)
    observed = routes.Observation({"level": value}, {}, 0.0, 0.1)
    decision = routes.select_route(plan, observed, 0.2)
    assert decision["status"] == verdict and decision["branchId"] == branch
    assert PROBE not in json.dumps(decision) and "value" not in decision["facts"][0]


def test_overlap_is_not_first_match(project):
    patch_rule(project, lambda data: data["routes"][1].update(when=data["routes"][0]["when"]))
    plan = routes.load_route_plan(project, RULE)
    decision = routes.select_route(plan, routes.Observation({"level": 10}, {}, 0, 0.1), 0.2)
    assert decision["status"] == "ambiguous" and decision["branchId"] is None
    assert list(decision["candidates"].values()) == ["true", "true"]


def test_fact_expiry_and_unknown_competitor(project):
    patch_rule(project, lambda data: (
        data["facts"].update(flag={"type": "boolean", "probe": "Project.Test.Open"}),
        data["routes"][1].update(when=[{"fact": "flag", "op": "eq", "value": False}]),
    ))
    plan = routes.load_route_plan(project, RULE)
    decision = routes.select_route(plan, routes.Observation({"level": 10}, {}, 0, 0.1), 0.2)
    assert decision["status"] == "unverified"
    assert decision["candidates"] == {"ready": "true", "locked": "unknown"}
    stale = routes.select_route(plan, routes.Observation({"level": 10, "flag": True}, {}, 0, 0.1), 2.1)
    assert stale["status"] == "unverified"
    assert all(fact["status"] == "stale" for fact in stale["facts"])


@pytest.mark.parametrize("edit", [
    lambda data: data.update(schemaVersion=True),
    lambda data: data.update(default="ready"),
    lambda data: data["routes"][0].update(when=[]),
    lambda data: data["routes"][0]["when"][0].update(op="eval"),
    lambda data: data["routes"][0]["when"][0].update(value=True),
    lambda data: data["routes"][0].update(scenario="../outside.json"),
    lambda data: data["routes"][0].update(scenario="route.json"),
    lambda data: data["facts"]["level"].update(probe="Project.Test.Level()"),
])
def test_invalid_rule_is_blocked_before_observation(project, edit):
    patch_rule(project, edit)
    with pytest.raises(ScenarioValidationError):
        routes.load_route_plan(project, RULE)


@pytest.mark.parametrize("steps", [
    [CLICK],
    [ASSERT, CLICK],
    [CLICK, CLICK, ASSERT],
    [{**CLICK, "force": True}, ASSERT],
    [{"action": "click", "path": "Canvas/Popup"}, ASSERT],
    [{"action": ["invalid"]}, ASSERT],
    [{"action": "play"}, ASSERT],
    [{"action": "invoke", "command": PROBE}, ASSERT],
    [{"action": "assert", "gameplay": {"command": PROBE, "equals": 10}}],
    [{"action": "assert", "ui": {"path": "Canvas", "scene": "Menu"}}],
    [{**ASSERT, "continueOnFailure": True}, CLICK, ASSERT],
])
def test_branch_cannot_skip_oracle_or_downgrade_guards(project, steps):
    put(project / "case.json", {"name": "case", "steps": steps})
    with pytest.raises(ScenarioValidationError):
        routes.load_route_plan(project, RULE)


def test_project_file_scope_and_duplicate_keys(project):
    outside = project.parent / "outside.json"
    outside.write_bytes((project / "case.json").read_bytes())
    (project / "escape.json").symlink_to(outside)
    patch_rule(project, lambda data: data["routes"][0].update(scenario="escape.json"))
    with pytest.raises(ScenarioValidationError, match="同一 Unity 工程"):
        routes.load_route_plan(project, RULE)
    (project / RULE).write_text('{"schemaVersion": 1, "schemaVersion": 2}')
    with pytest.raises(ScenarioValidationError, match="无法读取"):
        routes.load_route_plan(project, RULE)


class FakeBridge:
    def __init__(self, facts, *, supported=True, occluded=False, active=True):
        self.calls = []
        self.facts = iter(facts)
        self.supported = supported
        self.occluded = occluded
        self.active = active

    def get_capabilities(self):
        self.calls.append(("capabilities", None))
        return {"ok": True, "routes": [{"method": method, "path": path}
                                        for method, path in routes.ROUTE_REQUIREMENTS
                                        if self.supported or path != routes.PROBE_ROUTE]}

    def post(self, path, payload=None):
        self.calls.append((path, payload))
        if path == routes.PROBE_ROUTE:
            value = next(self.facts)
            if isinstance(value, Exception):
                raise value
            return {"ok": True, "values": {PROBE: value}}
        if path == routes.CLICK_ROUTE:
            if self.occluded:
                raise BridgeClientError("covered", code="occluded", body={"blockedBy": "Canvas/NewOverlay"})
            return {"ok": True, "clicked": "Canvas/Panel/Button"}
        if path == "session/start":
            return {"ok": True, "sessionId": payload["sessionId"]}
        return {"ok": True}

    def hierarchy_inspect(self, **params):
        self.calls.append(("hierarchy/inspect", params))
        return {"ok": True, "node": {**params, "activeInHierarchy": self.active}}


def run_cli(project, monkeypatch, fake, *args):
    from types import SimpleNamespace
    monkeypatch.setattr(cli, "discover", lambda _path: SimpleNamespace(
        base_url="http://127.0.0.1:10101", token="local", pid=1, unity_version="2022.3.62f2",
    ))
    monkeypatch.setattr(cli, "BridgeClient", lambda *_: fake)
    monkeypatch.setattr(cli, "_load_capture_config", lambda _: {"onScenarioStep": False, "onAssertFailure": False})
    monkeypatch.setattr(cli.ui_index, "runtime_binding", lambda *_: {"binding": "prefab"})
    cmd = cli.build_parser().parse_args(["--project", str(project), "scenario", *args, RULE])
    cmd.project_path = project
    return cli.cmd_scenario(cmd)


def test_preview_only_validates_and_reads_no_run(project, monkeypatch):
    fake = FakeBridge([10])
    decision = run_cli(project, monkeypatch, fake, "preview-routes")
    assert decision["routing"]["decision"]["branchId"] == "ready"
    assert [call[0] for call in fake.calls] == ["capabilities", routes.PROBE_ROUTE]
    assert not (project / ".unity-agent/sessions").exists()


def test_missing_bridge_route_does_not_create_session(project, monkeypatch):
    fake = FakeBridge([10], supported=False)
    with pytest.raises(BridgeClientError, match="unityctl doctor"):
        run_cli(project, monkeypatch, fake, "run-routes")
    assert [call[0] for call in fake.calls] == ["capabilities"]
    assert not (project / ".unity-agent/sessions").exists()


@pytest.mark.parametrize(("facts", "occluded", "active", "passed", "reason", "clicked"), [
    ([10, 10], False, True, True, "rechecked", True),
    ([10, 11], False, True, False, "facts_changed", False),
    ([10, None], False, True, False, "recheck_unverified", False),
    ([10, BridgeUnreachableError("secret")], False, True, False, "recheck_unverified", False),
    ([BridgeUnreachableError("secret")], False, True, False, None, False),
    ([10, 10], True, True, False, "rechecked", True),
    ([10, 10], False, False, False, "rechecked", True),
])
def test_recheck_and_indexed_dispatch_are_fail_closed(project, monkeypatch, facts, occluded, active, passed, reason, clicked):
    from unityctl.run_records import show_run

    fake = FakeBridge(facts, occluded=occluded, active=active)
    result = run_cli(project, monkeypatch, fake, "run-routes")
    assert result["ok"] is passed
    assert result["summary"]["status"] == ("passed" if passed else "failed")
    audit = result["scenario"]["routing"]
    assert audit.get("recheck", {}).get("code") == reason
    calls = [item for item in fake.calls if item[0] == routes.CLICK_ROUTE]
    assert len(calls) == int(clicked)
    assert fake.calls[-1] == ("session/end", {"requiredSessionId": result["sessionId"]})
    if clicked:
        assert calls[0][1]["requiredSessionId"] == result["sessionId"]
    assert not any(item[0].startswith("interaction/") for item in fake.calls)
    session = Path(result["sessionPath"])
    report = json.loads((session / "artifacts/scenario-result.json").read_text())
    events = read_events(session)
    assert report["routing"] == audit
    assert events[0]["type"] == "run-started" and events[-1]["status"] == report["status"]
    assert events[1]["type"] == "route-selected"
    assert any(row.get("command") == "POST ui-index/click" for row in events) is clicked
    assert "secret" not in json.dumps(events) and PROBE not in json.dumps(report)
    record = show_run(project, f"scenario:{result['sessionId']}")
    assert record["status"] == report["status"] and record["routing"] == audit


def test_observation_error_is_not_ui_absence(project):
    class NoScene:
        def hierarchy_inspect(self, **params):
            raise BridgeClientError("node not found", code="node_not_found")
        def hierarchy_roots(self):
            return {"ok": True, "scenes": [{"scene": "Another", "isLoaded": True}]}
    ctx = ScenarioContext(NoScene(), project, strict_ui=True)
    ok, evidence = evaluate_condition(ctx, "ui", {"path": "Canvas", "scene": "Menu", "exists": False}, 0)
    assert not ok and evidence["outcome"] == "unverified"


def test_watch_follows_actual_start_order_within_same_second(project):
    from unityctl.watch import select_session
    sessions = project / ".unity-agent/sessions"
    old = sessions / "2026-11-29_100000_z-old"
    new = sessions / "2026-11-29_100000_a-new"
    for path, at in [(old, "2026-11-29T10:00:00.100Z"), (new, "2026-11-29T10:00:00.200Z")]:
        path.mkdir(parents=True)
        (path / "run-events.jsonl").write_text(json.dumps({"type": "run-started", "at": at}) + "\n")
    assert select_session(project) == new and select_session(project, old.name) == old



def test_route_run_does_not_preempt_or_close_an_existing_session(project, monkeypatch):
    class BusyBridge(FakeBridge):
        def post(self, path, payload=None):
            assert path == "session/start" and payload["requireIdleSession"] is True
            self.calls.append((path, payload))
            raise BridgeClientError("occupied", code="session_busy")
    fake = BusyBridge([])
    with pytest.raises(BridgeClientError) as err:
        run_cli(project, monkeypatch, fake, "run-routes")
    assert err.value.code == "session_busy"
    assert [entry[0] for entry in fake.calls] == ["capabilities", "session/start"]


def test_route_read_deadline_failure_does_not_turn_into_false(project):
    class TimedOut:
        def post(self, path, payload=None):
            raise TimeoutError("unavailable")
    plan = routes.load_route_plan(project, RULE)
    observed = routes.observe_facts(plan, TimedOut(), now=lambda: 0.0)
    decision = routes.select_route(plan, observed, 0.0)
    assert decision["status"] == "unverified"
    assert all(item["status"] == "read_failed" for item in decision["facts"])
