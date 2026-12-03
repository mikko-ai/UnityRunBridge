"use strict";

const get = (id) => document.getElementById(id);
const labels = {
  running: "运行中", passed: "已通过", failed: "失败", skipped: "已跳过",
  interrupted: "已中断", unverified: "未断言", waiting: "等待任务", unknown: "状态未知",
  missing: "找不到会话", "not-recorded": "本次运行没有监看记录",
  "vision-session": "独立视觉会话",
};
const editorState = {
  idle: "空闲", compiling: "编译中", updating: "更新中", enteringPlay: "进入 Play Mode",
  playing: "Play Mode", exitingPlay: "退出 Play Mode", paused: "已暂停",
};
const actionNames = {
  "open-scene": "打开场景", play: "进入 Play Mode", stop: "退出 Play Mode",
  "indexed-click": "索引点击", "wait-for": "等待条件", assert: "断言", click: "点击", screenshot: "截图",
  snapshot: "截图", "click-at": "按画面点击", gameplay: "读取 Unity 探针", input: "输入", "set-value": "设置控件值", invoke: "调用探针",
  "game-view-gesture": "连续手势",
};
let currentSession = null;
let chosenStep = null;
let stepRows = [];
let visibleFrame = "";
let unavailableFrame = "";
let eventCount = -1;
let runStart = null;
let runEnd = null;
let lastEventAt = null;
let routeDecision = null;
let routeRecheck = null;
let routeSteps = null;
let lastConnectionAt = null;
const rows = new Map();
let latestState = null;
let replay = null;
const idleGap = 3000;
const shortenedGap = 1000;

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
  const active = state.status === "running" && !replay;
  const start = readTime(runStart?.at ?? replay?.items[0]?.event.at);
  const recordedEnd = replay?.items.at(-1)?.event;
  const end = runEnd || recordedEnd?.type === "run-finished";
  const stopAt = replay ? readTime(recordedEnd?.at) : runEnd ? readTime(runEnd.at) : lastEventAt;
  const total = elapsed(start, active ? now : stopAt);
  const runTime = get("run-time");
  runTime.hidden = total === null;
  if (total !== null) {
    const label = end ? "总耗时" : active ? "已运行" : "已记录耗时";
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

function replayStep() {
  return stepRows.findLast((step) => step.status !== "skipped");
}

function pickFrame() {
  if (chosenStep !== null) return stepRows.find((step) => step.stepIndex === chosenStep && step.frame);
  if (replay) {
    const step = replayStep();
    return step?.frame ? step : null;
  }
  return stepRows.filter((step) => step.frame).at(-1);
}

function normalizedPoint(point) {
  return point && [point.x, point.y].every((n) => Number.isFinite(n) && n >= 0 && n <= 1);
}

function renderGesture(gesture, imageReady) {
  const points = gesture?.points;
  const visible = imageReady && Array.isArray(points) && points.length > 0 && points.length <= 128
    && points.every(normalizedPoint);
  get("gesture-overlay").toggleAttribute("hidden", !visible);
  if (visible) {
    const coords = points.map(({x, y}) => `${x * 1000},${y * 1000}`).join(" ");
    get("gesture-halo").setAttribute("points", coords);
    get("gesture-path").setAttribute("points", coords);
    get("gesture-end").setAttribute("cx", points.at(-1).x * 1000);
    get("gesture-end").setAttribute("cy", points.at(-1).y * 1000);
  }
  return visible;
}

function renderFrame() {
  const step = pickFrame();
  const url = step ? `frame/${encodeURIComponent(currentSession)}/${encodeURIComponent(step.frame)}` : "";
  const missingFrame = Boolean(url && unavailableFrame === url);
  get("placeholder").hidden = Boolean(step) && !missingFrame;
  get("projection").hidden = !step || missingFrame;
  get("follow").hidden = chosenStep === null && !replay;
  if (url !== visibleFrame) {
    visibleFrame = url;
    if (url) get("frame").src = url;
    else get("frame").removeAttribute("src");
  }
  const point = step?.marker;
  const imageReady = !missingFrame && get("frame").complete && get("frame").naturalWidth > 0;
  const valid = imageReady && normalizedPoint(point);
  const trajectory = renderGesture(step?.gesture, imageReady);
  const marker = get("marker");
  marker.toggleAttribute("hidden", !valid);
  if (valid) {
    const translation = `translate(${point.x * 1000} ${point.y * 1000})`;
    for (const child of marker.children) child.setAttribute("transform", translation);
  }
  writeText(get("frame-caption"), missingFrame ? "已记录的截图已不可用。" : step
    ? `${replay ? "回放" : chosenStep === null ? "最新" : "回看"} · 步骤 ${step.stepIndex + 1} · ${step.id}${valid ? " · 已标记点击落点" : ""}${trajectory ? " · 已派发的手势轨迹" : ""}`
    : replay ? "该时段未采集画面，仍可查看操作和断言。" : "按步骤更新，不是视频直播。");
}

function updateRows() {
  const list = get("steps");
  const followScroll = list.scrollHeight - list.clientHeight - list.scrollTop < 36;
  const current = replay ? replayStep() : null;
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
        if (replay?.playing) {
          cancelAnimationFrame(replay.animation);
          replay.playing = false;
          toggleText();
        }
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
      rows.set(step.stepIndex, {li, caption, button, status, time, details, why, command, result});
    }
    const {li, caption, button, status, details, why, command, result} = rows.get(step.stepIndex);
    if (step === current) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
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
        : step.gesture ? `输入已派发 · ${step.gesture.released ? "指针已释放" : "未确认释放"} · ${step.code || ""}；场景响应需独立验证`
        : step.clicked ? `实际命中：${step.clicked}` : step.code ? `结果：${step.code}` : step.hasFinished ? "" : "等待命令返回"));
    }
  }
  if (chosenStep === null && followScroll) list.scrollTop = list.scrollHeight;
  get("timeline-empty").hidden = stepRows.length > 0;
}

function clearSteps() {
  eventCount = -1;
  chosenStep = null;
  rows.clear();
  get("steps").replaceChildren();
}

function buildReplay(events, skip) {
  const seq = (event, index) => Number.isSafeInteger(event.sequence) ? event.sequence : index + 1;
  const ordered = events.map((event, index) => ({event, order: seq(event, index)}))
    .sort((a, b) => a.order - b.order);
  const origin = ordered.map(({event}) => readTime(event.at)).find((value) => value !== null) ?? 0;
  const active = new Set();
  let raw = 0;
  let time = 0;
  return ordered.map(({event}) => {
    const next = Math.max(raw, (readTime(event.at) ?? (origin + raw)) - origin);
    const gap = next - raw;
    time += skip && !active.size && gap > idleGap ? shortenedGap : gap;
    raw = next;
    if (event.type === "step-started") active.add(event.stepIndex);
    if (event.type === "step-finished") active.delete(event.stepIndex);
    return {event, raw, time};
  });
}

function indexAt(items, property, value) {
  let lo = 0;
  let hi = items.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (items[mid][property] <= value) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function replayClock(items, from, to, value) {
  const index = indexAt(items, from, value);
  if (!index) return 0;
  const left = items[index - 1];
  const right = items[index];
  return right ? left[to] + (right[to] - left[to]) * (value - left[from]) / (right[from] - left[from])
    : left[to];
}

function playbackSpeed() {
  return Number(get("replay-speed").value) || 2;
}

function toggleText() {
  writeText(get("replay-toggle"), replay?.playing ? "暂停"
    : replay && replay.time < replay.items.at(-1).time ? "继续播放" : "播放回放");
}

function seekReplay(to) {
  if (!replay) return;
  const {items} = replay;
  replay.time = Math.min(Math.max(to, 0), items.at(-1).time);
  const count = indexAt(items, "time", replay.time);
  if (count < eventCount) clearSteps();
  const wasManual = chosenStep !== null;
  chosenStep = null;
  if (eventCount !== count) {
    updateTimeline({...latestState, events: items.slice(0, count).map(item => item.event)});
    writeText(get("run-status"), "回放 · 已完成记录");
  } else if (wasManual) {
    renderFrame();
  }
  const progress = get("replay-seek");
  const raw = replayClock(items, "time", "raw", replay.time);
  const position = clock(raw);
  const total = clock(items.at(-1).raw);
  progress.value = String(Math.round(raw));
  progress.setAttribute("aria-valuetext", `${position} / ${total}`);
  writeText(get("replay-clock"), `${position} / ${total}`);
}

function playbackTick(now) {
  if (!replay?.playing) return;
  seekReplay(replay.time + Math.max(0, now - replay.lastTick) * playbackSpeed());
  replay.lastTick = now;
  if (replay.time < replay.items.at(-1).time) {
    replay.animation = requestAnimationFrame(playbackTick);
  } else {
    replay.playing = false;
    toggleText();
  }
}

function stopReplay() {
  if (!replay) return;
  cancelAnimationFrame(replay.animation);
  replay = null;
  toggleText();
}

function showPlaybackControls(state) {
  const available = state.scope === "session" && state.events.length >= 2
    && ["passed", "failed", "unverified", "interrupted", "skipped"].includes(state.status);
  get("replay-controls").hidden = !available;
  if (!available && replay) {
    stopReplay();
    clearSteps();
  }
  if (available && !replay) {
    const duration = elapsed(readTime(state.events[0].at), readTime(state.events.at(-1).at)) ?? 0;
    get("replay-seek").max = String(duration);
    get("replay-seek").value = "0";
    writeText(get("replay-clock"), `00:00 / ${clock(duration)}`);
  }
}

function beginReplay() {
  clearSteps();
  replay = {items: buildReplay(latestState.events, get("replay-skip").checked !== false),
    time: 0, playing: false, animation: null, lastTick: null};
  seekReplay(0);
}

function updateConnectionNote(text) {
  const note = get("connection-note");
  note.hidden = !text;
  writeText(note, text);
}

function watchUnreachable() {
  const status = get("run-status");
  status.dataset.status = "interrupted";
  if (!replay) writeText(status, "监看连接暂不可用 · 正在重试");
  writeText(get("editor"), "Bridge 状态未知");
  updateConnectionNote(lastConnectionAt ? `最后读取：${lastConnectionAt}` : "");
}

function receive(state) {
  globalThis.realtimeWatch?.setEnabled(state.livePreviewEnabled === true);
  globalThis.realtimeWatch?.setEvidence(state.visionEvidence);
  const fixed = state.scope === "session";
  writeText(get("editor"), state.editor.online ? `Bridge 在线 · ${editorState[state.editor.state] || "状态未知"}` : "Bridge 离线");
  writeText(get("session-scope"), fixed ? `本次会话：${state.sessionId}`
    : `项目最近记录（不固定到本次）${state.sessionId ? `：${state.sessionId}` : ""}`);
  const sessionLink = get("session-link");
  sessionLink.hidden = fixed || !state.sessionId;
  if (!sessionLink.hidden) sessionLink.href = `session/${encodeURIComponent(state.sessionId)}/`;
  else sessionLink.removeAttribute("href");
  lastConnectionAt = new Date().toLocaleTimeString("zh-CN");
  const newSession = currentSession !== state.sessionId;
  if (newSession) {
    currentSession = state.sessionId;
    unavailableFrame = "";
    stopReplay();
    clearSteps();
  }
  latestState = state;
  showPlaybackControls(state);
  if (!replay) updateTimeline(state);
  updateConnectionNote(!state.editor.online && state.events.length && lastEventAt !== null
    ? `已保存记录 · 最后一条：${new Date(state.events.at(-1).at).toLocaleTimeString("zh-CN")}` : "");
}

function updateTimeline(state) {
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
    writeText(get("run-name"), start?.name || (state.livePreviewEnabled ? state.sessionId : "尚无监看会话"));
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
    : state.status === "waiting" && state.scope === "session" ? "等待本次运行"
    : labels[state.status] || "状态未知");
  updateTimes(state, Date.now());
}

get("frame").addEventListener("load", renderFrame);
get("frame").addEventListener("error", () => {
  if (visibleFrame) unavailableFrame = visibleFrame;
  renderFrame();
});

get("replay-toggle").addEventListener("click", () => {
  if (!latestState || get("replay-controls").hidden) return;
  if (!replay || replay.time >= replay.items.at(-1).time) beginReplay();
  if (replay.playing) {
    cancelAnimationFrame(replay.animation);
    replay.playing = false;
  } else {
    replay.lastTick = performance.now();
    replay.playing = true;
    replay.animation = requestAnimationFrame(playbackTick);
  }
  toggleText();
});

get("replay-seek").addEventListener("input", () => {
  const raw = Number(get("replay-seek").value);
  if (!replay) beginReplay();
  seekReplay(replayClock(replay.items, "raw", "time", raw));
  replay.lastTick = performance.now();
  toggleText();
});

get("replay-skip").addEventListener("change", () => {
  if (!replay) return;
  const raw = replayClock(replay.items, "time", "raw", replay.time);
  replay.items = buildReplay(latestState.events, get("replay-skip").checked);
  seekReplay(replayClock(replay.items, "raw", "time", raw));
  replay.lastTick = performance.now();
});

get("follow").addEventListener("click", () => {
  chosenStep = null;
  if (replay) {
    stopReplay();
    clearSteps();
    receive(latestState);
  }
  renderFrame();
  get("screen-title").focus();
});

async function poll() {
  try {
    const response = await fetch("state", {cache: "no-store", signal: AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error("read failed");
    receive(await response.json());
  } catch {
    watchUnreachable();
  } finally {
    const terminal = latestState?.scope === "session" && get("replay-controls").hidden === false;
    setTimeout(poll, terminal ? 2500 : 450);
  }
}

poll();
