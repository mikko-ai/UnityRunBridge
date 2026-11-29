"""Fail-closed selection and read-only facts for project-defined Scenario routes."""

import json
import math
import operator
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from unityctl.client import BridgeClientError
from unityctl.scenario import ScenarioValidationError, _build_result, validate_scenario

PROBE_ROUTE = "gameplay/route-facts"
CLICK_ROUTE = "ui-index/click"
ROUTE_REQUIREMENTS = (
    ("POST", PROBE_ROUTE), ("POST", "session/start"), ("POST", "session/end"),
    ("GET", "hierarchy/inspect"), ("GET", "hierarchy/roots"), ("POST", "capture/screenshot"), ("POST", CLICK_ROUTE),
)
ID_PATTERN = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
PROBE_PATTERN = re.compile(r"(?:[a-zA-Z_][a-zA-Z0-9_]*\.)+[a-zA-Z_][a-zA-Z0-9_]*")
COMPARE = {
    "eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "ge": operator.ge,
    "lt": operator.lt, "le": operator.le,
}


@dataclass(frozen=True)
class RoutePlan:
    name: str
    max_age_ms: int
    facts: dict[str, dict[str, Any]]
    routes: list[dict[str, Any]]
    scenarios: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Observation:
    values: dict[str, Any]
    issues: dict[str, str]
    started: float
    finished: float


def _require(test: bool, message: str) -> None:
    if not test:
        raise ScenarioValidationError([message])


def _ident(value: Any) -> bool:
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _number(value: Any) -> bool:
    return (type(value) is int and abs(value) <= 2**53 - 1) or (type(value) is float and math.isfinite(value))


def _matches(value: Any, spec: dict[str, Any]) -> bool:
    if spec["type"] == "boolean":
        return type(value) is bool
    if spec["type"] == "number":
        return _number(value)
    return isinstance(value, str) and value in spec["values"]


def _read_project_json(root: Path, path: Path) -> Any:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("JSON 对象含重复键")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("JSON 含非有限数字")

    try:
        resolved = path.resolve()
        _require(resolved.is_relative_to(root) and resolved.suffix == ".json" and resolved.is_file(),
                 "规则与 Scenario 必须是同一 Unity 工程内的 .json 文件")
        _require(resolved.stat().st_size <= 256 * 1024, "规则或 Scenario 超过 256 KiB")
        return json.loads(resolved.read_text(encoding="utf-8"), object_pairs_hook=unique,
                          parse_constant=reject_constant)
    except ScenarioValidationError:
        raise
    except (ValueError, OSError, RuntimeError) as exc:
        raise ScenarioValidationError(["无法读取工程内规则或 Scenario JSON"]) from exc


def load_route_plan(project: Path, file: str | Path) -> RoutePlan:
    root = project.resolve()
    path = Path(file).expanduser()
    data = _read_project_json(root, root / path)
    _require(isinstance(data, dict) and set(data) <= {"$schema", "schemaVersion", "name", "maxAgeMs", "facts", "routes"}
             and isinstance(data.get("$schema", ""), str) and type(data.get("schemaVersion")) is int and data["schemaVersion"] == 1,
             "规则格式仅支持 schemaVersion 1")
    name, facts, routes = (data.get(key) for key in ("name", "facts", "routes"))
    age = data.get("maxAgeMs", 2000)
    _require(_ident(name) and type(age) is int and 100 <= age <= 10000, "规则 name 或 maxAgeMs 不合法")
    _require(isinstance(facts, dict) and 1 <= len(facts) <= 16, "facts 需声明 1 到 16 个只读事实")
    _require(isinstance(routes, list) and 1 <= len(routes) <= 32, "routes 需声明 1 到 32 个分支")
    probes = set()
    for key, spec in facts.items():
        _require(_ident(key) and isinstance(spec, dict), "事实 ID 或定义不合法")
        kind, probe = spec.get("type"), spec.get("probe")
        _require(kind in ("boolean", "number", "enum") and isinstance(probe, str) and
                 len(probe) <= 192 and PROBE_PATTERN.fullmatch(probe) is not None and probe not in probes,
                 f"事实 {key} 的类型或探针无效；探针不能复用")
        probes.add(probe)
        expected = {"type", "probe", "values"} if kind == "enum" else {"type", "probe"}
        _require(set(spec) == expected, f"事实 {key} 的字段不合法")
        if kind == "enum":
            values = spec["values"]
            _require(isinstance(values, list) and 1 <= len(values) <= 32 and
                     all(_ident(value) for value in values) and len(set(values)) == len(values),
                     f"事实 {key} 的枚举值不合法")
    scenarios = {}
    used: set[str] = set()
    for route in routes:
        _require(isinstance(route, dict) and set(route) == {"id", "when", "scenario"},
                 "分支仅允许 id、when、scenario")
        route_id, predicates, file = (route[key] for key in ("id", "when", "scenario"))
        _require(_ident(route_id) and route_id not in scenarios, "分支 ID 无效或重复")
        _require(isinstance(predicates, list) and 1 <= len(predicates) <= 32, f"{route_id} 必须声明非空条件")
        for predicate in predicates:
            _require(isinstance(predicate, dict) and set(predicate) == {"fact", "op", "value"},
                     f"{route_id} 条件仅允许 fact、op、value")
            fact, op, value = (predicate[key] for key in ("fact", "op", "value"))
            _require(isinstance(fact, str) and fact in facts and isinstance(op, str) and op in COMPARE
                     and _matches(value, facts[fact]) and (op in {"eq", "ne"} or facts[fact]["type"] == "number"),
                     f"{route_id} 的条件类型或比较符不合法")
            used.add(fact)
        _require(isinstance(file, str) and file and not Path(file).is_absolute() and ".." not in Path(file).parts,
                 f"{route_id} 必须引用工程根目录下的相对路径")
        scenario = _read_project_json(root, root / file)
        _validate_branch(scenario, route_id)
        scenarios[route_id] = scenario
    _require(used == set(facts), "声明的所有事实都必须被规则引用")
    return RoutePlan(name, age, facts, routes, scenarios)


def _validate_branch(scenario: Any, route_id: str) -> None:
    errors = validate_scenario(scenario)
    _require(not errors, f"{route_id} 的 Scenario 无效：{'；'.join(errors)}")
    _require(set(scenario) <= {"$schema", "name", "description", "defaults", "steps"} and
             isinstance(scenario["name"], str) and isinstance(scenario.get("description", ""), str),
             f"{route_id} 禁止嵌套或未知 Scenario 字段")
    defaults = scenario.get("defaults") or {}
    _require(set(defaults) <= {"waitTimeoutSeconds"}, f"{route_id} 禁止未知默认值")
    steps = scenario["steps"]
    _require(len(steps) <= 32, f"{route_id} 最多允许 32 个步骤")
    click_seen = False
    verified = False
    for index, step in enumerate(steps):
        action = step["action"]
        prefix = f"{route_id} step[{index}]"
        shared = {"action", "id"}
        _require("id" not in step or _ident(step["id"]), f"{prefix} 的 id 无效")
        if action == "indexed-click":
            _require(not click_seen and set(step) <= shared | {"controlId", "root", "scene", "instanceRoot"},
                     f"{prefix} 只允许一次非强制索引点击；禁止普通或坐标点击")
            click_seen = True
            verified = False
        elif action in {"assert", "wait-for"}:
            _require(set(step) <= shared | {"ui", "timeoutSeconds"} and type(step.get("ui")) is dict,
                     f"{prefix} 仅允许独立的 UI 断言，不可用探针结果自证")
            ui = step["ui"]
            _require(set(ui) <= {"path", "scene", "exists", "interactable", "activeInHierarchy"} and
                     all(isinstance(ui.get(key), str) and ui[key].strip() for key in ("path", "scene")) and
                     not ui["path"].lstrip("-").isdigit() and
                     any(key in ui for key in ("exists", "interactable", "activeInHierarchy")) and
                     all(type(ui[key]) is bool for key in ("exists", "interactable", "activeInHierarchy") if key in ui),
                     f"{prefix} 需明确场景、层级路径及至少一项结构化布尔断言")
            verified |= action == "assert"
        else:
            _require(action == "screenshot" and set(step) <= shared | {"expectedSize"},
                     f"{prefix} 不允许 {action}；规则执行器不控制 Play Mode、不执行任意命令")
    _require(verified, f"{route_id} 必须有独立断言，索引点击后还要再次断言")


def require_route_support(client: Any, *, executing: bool, clicking: bool) -> None:
    response = client.get_capabilities()
    routes = response.get("routes", []) if isinstance(response, dict) else []
    declared = {
        (item.get("method"), item.get("path")) for item in routes if isinstance(item, dict)
        and isinstance(item.get("method"), str) and isinstance(item.get("path"), str)
    } if isinstance(routes, list) else set()
    needed = {("POST", PROBE_ROUTE)}
    if executing:
        needed.update(ROUTE_REQUIREMENTS[:-1])
    if clicking:
        needed.add(("POST", CLICK_ROUTE))
    missing = sorted(needed - declared)
    if not isinstance(response, dict) or response.get("ok") is not True or missing:
        checks = " ".join(f"--require-route {method} {path}" for method, path in missing or sorted(needed))
        raise BridgeClientError(f"运行态 Bridge 未证明所需路由；请执行 unityctl doctor {checks}",
                                code="bridge_capability_missing")


def observe_facts(plan: RoutePlan, client: Any, now: Callable[[], float] = time.monotonic) -> Observation:
    started = now()
    try:
        data = client.post(PROBE_ROUTE, {"probes": [spec["probe"] for spec in plan.facts.values()]})
        results = data.get("values") if isinstance(data, dict) and data.get("ok") is True else None
    except (BridgeClientError, OSError, ValueError):
        results = None
    finished = now()
    values, issues = {}, {}
    for key, spec in plan.facts.items():
        probe = spec["probe"]
        if not isinstance(results, dict):
            issues[key] = "read_failed"
        elif probe not in results or results[probe] is None:
            issues[key] = "missing"
        elif not _matches(results[probe], spec):
            issues[key] = "invalid_value"
        else:
            values[key] = results[probe]
    return Observation(values, issues, started, finished)


def select_route(plan: RoutePlan, observed: Observation, now: float) -> dict[str, Any]:
    """Pure selector: do not retain values or turn unavailable evidence into false."""
    age = max(0, (now - observed.started) * 1000)
    issues = dict(observed.issues)
    for key in plan.facts:
        if age > plan.max_age_ms or now < observed.finished:
            issues[key] = "stale"
        elif key not in observed.values:
            issues.setdefault(key, "missing")
        elif not _matches(observed.values[key], plan.facts[key]):
            issues.setdefault(key, "invalid_value")
    candidates = {}
    for route in plan.routes:
        tests = [
            None if item["fact"] in issues else COMPARE[item["op"]](observed.values[item["fact"]], item["value"])
            for item in route["when"]
        ]
        candidates[route["id"]] = "false" if False in tests else "unknown" if None in tests else "true"
    matched = [key for key, state in candidates.items() if state == "true"]
    decision = ("ambiguous" if len(matched) > 1 else "unverified" if issues else
                "selected" if len(matched) == 1 else "no_match")
    return {
        "schemaVersion": 1, "ruleId": plan.name, "status": decision,
        "branchId": matched[0] if decision == "selected" else None,
        "candidates": candidates,
        "facts": [{"id": key, "type": spec["type"], "source": "gameplay/route-facts",
                   "status": issues.get(key, "known")} for key, spec in plan.facts.items()],
        "readMs": round((observed.finished - observed.started) * 1000),
        "ageMs": round(age),
    }


def guard_route(plan, initial, client, now, audit):
    refreshed = observe_facts(plan, client, now)
    decision = select_route(plan, refreshed, now())
    initial_status = select_route(plan, initial, now())["status"]
    reason = "rechecked"
    if initial_status != "selected":
        reason = "initial_facts_expired"
    elif decision["status"] != "selected":
        reason = f"recheck_{decision['status']}"
    elif initial.values != refreshed.values:
        reason = "facts_changed"
    audit.update(decision, code=reason)
    if reason != "rechecked":
        return {"code": reason, "outcome": "unverified", "message": "点击前复核未通过，未派发点击"}
    return None


def rejected_result(name: str, decision: dict[str, Any]) -> dict[str, Any]:
    result = _build_result({"name": name}, [])
    return {**result, "status": "failed", "routing": {"decision": decision}}
