"use strict";

const get = (id) => document.getElementById(id);
const labels = {
  running: "运行中", passed: "已通过", failed: "失败", skipped: "已跳过",
  interrupted: "已中断", unverified: "未断言", waiting: "等待任务", unknown: "状态未知",
};
const editorState = {
  idle: "空闲", compiling: "编译中", updating: "更新中", enteringPlay: "进入 Play Mode",
  playing: "Play Mode", exitingPlay: "退出 Play Mode", paused: "已暂停",
};
const actionNames = {
  "open-scene": "打开场景", play: "进入 Play Mode", stop: "退出 Play Mode",
  "indexed-click": "索引点击", "wait-for": "等待条件", assert: "断言", click: "点击", screenshot: "截图",
  snapshot: "截图", "click-at": "按画面点击", gameplay: "读取 Unity 探针", input: "输入", "set-value": "设置控件值", invoke: "调用探针",
};
let currentSession = null;
let chosenStep = null;
let stepRows = [];
let visibleFrame = "";
let eventCount = -1;
let runStart = null;
let runEnd = null;
let lastEventAt = null;
let routeDecision = null;
let routeRecheck = null;
let routeSteps = null;
const rows = new Map();

function writeText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function readTime(at) {
  const value = typeof at === "string" ? Date.parse(at.replace(/(\.\d{3})\d+/, "$1")) : NaN;
  return Number.isFinite(value) ? value : null;
}

function elapsed(start, end) {
  return start !== null && end !== null ? Math.max(0, end - start) : null;
}

function clock(ms) {
  const seconds = Math.floor(ms / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return [...(hours ? [hours] : []), minutes, seconds % 60]
    .map((part) => String(part).padStart(2, "0")).join(":");
}

function stepDuration(ms) {
  if (ms === 0) return "0 秒";
  if (ms < 100) return "< 0.1 秒";
  return ms < 60_000 ? `${(ms / 1000).toFixed(1)} 秒` : clock(ms);
}

function updateTimes(state, now) {
  const active = state.status === "running";
  const start = readTime(runStart?.at);
  const finish = readTime(runEnd?.at);
  const total = elapsed(start, runEnd ? finish : (active ? now : lastEventAt));
  const runTime = get("run-time");
  runTime.hidden = total === null;
  if (total !== null) {
    const label = runEnd ? "总耗时" : active ? "已运行" : "已记录耗时";
    writeText(runTime, `${label} ${clock(total)}`);
  }
  for (const step of stepRows) {
    const offset = elapsed(start, step.startedAt);
    const executing = active && step.status === "running" && !step.hasFinished;
    const took = elapsed(step.startedAt, executing ? now : step.finishedAt);
    const parts = [
      offset === null ? null : `+${clock(offset)}`,
      took === null ? null : `${executing ? "已执行" : "耗时"} ${stepDuration(took)}`,
    ].filter(Boolean);
    const time = rows.get(step.stepIndex).time;
    time.hidden = !parts.length;
    writeText(time, parts.join(" · "));
  }
}

function pickFrame() {
  if (chosenStep !== null) return stepRows.find((step) => step.stepIndex === chosenStep && step.frame);
  return stepRows.filter((step) => step.frame).at(-1);
}

function renderFrame() {
  const step = pickFrame();
  const url = step ? `frame/${encodeURIComponent(currentSession)}/${encodeURIComponent(step.frame)}` : "";
  get("placeholder").hidden = Boolean(step);
  get("projection").hidden = !step;
  get("follow").hidden = chosenStep === null;
  if (url !== visibleFrame) {
    visibleFrame = url;
    if (url) get("frame").src = url;
    else get("frame").removeAttribute("src");
  }
  const point = step?.marker;
  const valid = point && get("frame").complete && get("frame").naturalWidth > 0 && [point.x, point.y].every((value) => Number.isFinite(value) && value >= 0 && value <= 1);
  const marker = get("marker");
  marker.toggleAttribute("hidden", !valid);
  if (valid) {
    const translation = `translate(${point.x * 1000} ${point.y * 1000})`;
    for (const child of marker.children) child.setAttribute("transform", translation);
  }
  writeText(get("frame-caption"), step
    ? `${chosenStep === null ? "最新" : "回看"} · 步骤 ${step.stepIndex + 1} · ${step.id}${valid ? " · 已标记点击落点" : ""}`
    : "按步骤更新，不是视频直播。");
}

function updateRows() {
  const list = get("steps");
  const followScroll = list.scrollHeight - list.clientHeight - list.scrollTop < 36;
  for (const step of stepRows) {
    if (!rows.has(step.stepIndex)) {
      const li = document.createElement("li");
      const index = document.createElement("span");
      index.className = "muted";
      index.textContent = String(step.stepIndex + 1).padStart(2, "0");
      const caption = document.createElement("span");
      caption.className = "step-id";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "step-id";
      button.addEventListener("click", () => {
        chosenStep = step.stepIndex;
        renderFrame();
      });
      const status = document.createElement("span");
      const time = document.createElement("span");
      time.className = "step-time muted";
      const details = document.createElement("details");
      details.className = "step-detail";
      details.open = true;
      const summary = document.createElement("summary");
      summary.textContent = "操作详情";
      const why = document.createElement("p");
      const command = document.createElement("code");
      const result = document.createElement("p");
      details.append(summary, why, command, result);
      li.append(index, caption, button, status, time, details);
      list.append(li);
      rows.set(step.stepIndex, {caption, button, status, time, details, why, command, result});
    }
    const {caption, button, status, details, why, command, result} = rows.get(step.stepIndex);
    const label = `${actionNames[step.action] || step.action} · ${step.id}${step.code ? ` · ${step.code}` : ""}`;
    writeText(caption, label);
    writeText(button, label);
    caption.hidden = Boolean(step.frame);
    button.hidden = !step.frame;
    writeText(status, step.outcome === "unverified" ? "未核实" : labels[step.status] || "状态未知");
    status.dataset.status = step.status;
    details.hidden = !step.why;
    if (step.why) {
      writeText(why, `目的：${step.why}`);
      writeText(command, step.command || "");
      const v = step.verification;
      const actual = v && (v.found ? JSON.stringify(v.actual) ?? "非标量" : "未返回");
      const checks = Array.isArray(step.checks) && step.checks.length
        ? step.checks.map(c => `${c.field}：预期 ${JSON.stringify(c.expected)}，实际 ${JSON.stringify(c.actual)}`).join("；")
        : "";
      writeText(result, checks || (v
        ? `验证：${v.field}，预期 ${JSON.stringify(v.expected)}，实际 ${actual}（${v.passed ? "通过" : "失败"}）`
        : step.clicked ? `实际命中：${step.clicked}` : step.code ? `结果：${step.code}` : step.hasFinished ? "" : "等待命令返回"));
    }
  }
  if (chosenStep === null && followScroll) list.scrollTop = list.scrollHeight;
  get("timeline-empty").hidden = stepRows.length > 0;
}

function receive(state) {
  writeText(get("editor"), state.editor.online ? `Bridge 在线 · ${editorState[state.editor.state] || "状态未知"}` : "Bridge 离线");
  const newSession = currentSession !== state.sessionId;
  if (newSession) {
    currentSession = state.sessionId;
    chosenStep = null;
    eventCount = -1;
    rows.clear();
    get("steps").replaceChildren();
  }
  if (eventCount !== state.events.length) {
    eventCount = state.events.length;
    const byStep = new Map();
    runStart = null;
    runEnd = null;
    lastEventAt = null;
    routeDecision = null;
    routeRecheck = null;
    routeSteps = null;
    for (const event of state.events) {
      if (event.type === "run-started") runStart = event;
      if (event.type === "run-finished") runEnd = event;
      if (event.type === "route-selected") {
        routeDecision = event.routing;
        routeSteps = event.stepsTotal;
      }
      if (event.type === "route-rechecked") routeRecheck = event.routing;
      const at = readTime(event.at);
      if (at !== null) lastEventAt = at;
      if (!Number.isInteger(event.stepIndex)) continue;
      const step = {startedAt: null, finishedAt: null, hasFinished: false, ...byStep.get(event.stepIndex), ...event};
      if (event.type === "step-started") step.startedAt = at;
      if (event.type === "step-finished") {
        step.finishedAt = at;
        step.hasFinished = true;
      }
      byStep.set(event.stepIndex, step);
    }
    stepRows = [...byStep.values()];
    const start = runStart;
    const total = routeSteps ?? start?.stepsTotal;
    const routeStates = {selected: "已选中", no_match: "无匹配", ambiguous: "规则冲突", unverified: "事实未核实"};
    const recheckStates = {rechecked: "通过", initial_facts_expired: "原观察已过期", facts_changed: "事实已变化",
      recheck_ambiguous: "规则冲突", recheck_no_match: "无匹配", recheck_unverified: "事实未核实"};
    const facts = {known: "已读取", missing: "不可用", stale: "过期", invalid_value: "值不合法", read_failed: "读取失败"};
    const routeLabel = routeDecision
      ? `规则 ${routeDecision.ruleId} · ${routeStates[routeDecision.status] || "未知"}` +
        (routeDecision.branchId ? ` · 分支 ${routeDecision.branchId}` : " · 未派发动作")
      : "";
    const checkLabel = routeRecheck ? ` · 点击前复核：${recheckStates[routeRecheck.code] || "未核实"}` : "";
    writeText(get("routing-status"), routeLabel + checkLabel);
    const snapshot = routeRecheck || routeDecision;
    const factList = Array.isArray(snapshot?.facts)
      ? snapshot.facts.map(fact => `${fact.id}（${facts[fact.status] || "未知"}）`).join("、") : "";
    const candidates = Object.entries((routeRecheck || routeDecision)?.candidates || {})
      .map(([id, verdict]) => `${id}：${({true: "满足", false: "排除", unknown: "未知"})[verdict] || "未知"}`).join("、");
    writeText(get("routing-facts"), factList
      ? `候选：${candidates}。事实：${factList} · Bridge 只读探针 · ${snapshot.readMs} ms（值不落盘）` : "");
    writeText(get("run-name"), start?.name || "尚无监看会话");
    writeText(get("step-count"), start ? Number.isInteger(total) ? `${stepRows.length} / ${total}` : `${stepRows.length} 步` : "");
    updateRows();
    renderFrame();
  }
  const running = stepRows.find((step) => step.status === "running");
  const status = get("run-status");
  status.dataset.status = state.status;
  const routeFailure = routeRecheck && routeRecheck.code !== "rechecked" || routeDecision && routeDecision.status !== "selected";
  writeText(status, state.status === "running"
    ? (running ? `运行中 · 第 ${running.stepIndex + 1} 步`
      : runStart?.kind === "agent" ? "等待 Agent 下一步" : "等待下一步")
    : state.status === "failed" && routeFailure ? "失败 · 未派发点击"
    : labels[state.status] || "状态未知");
  updateTimes(state, Date.now());
}

get("frame").addEventListener("load", renderFrame);

get("follow").addEventListener("click", () => {
  chosenStep = null;
  renderFrame();
  get("screen-title").focus();
});

async function poll() {
  try {
    const response = await fetch("state", {cache: "no-store", signal: AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error("read failed");
    receive(await response.json());
  } catch {
    const status = get("run-status");
    status.dataset.status = "interrupted";
    writeText(status, "监看连接暂不可用 · 正在重试");
  } finally {
    setTimeout(poll, 450);
  }
}

poll();
