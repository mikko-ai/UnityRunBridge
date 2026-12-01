const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const test = require("node:test");
const {createContext, runInContext} = require("node:vm");

const source = readFileSync(join(__dirname, "../unityctl/watch_assets/watch.js"), "utf8");
const origin = Date.parse("2026-11-25T12:00:00Z");
const at = (seconds) => new Date(origin + seconds * 1000).toISOString();

function monitor() {
  const node = () => ({
    textContent: "", dataset: {}, children: [], attributes: {},
    handlers: {},
    addEventListener(name, fn) { this.handlers[name] = fn; },
    removeAttribute(name) { delete this.attributes[name]; },
    toggleAttribute(name, enabled) { if (enabled) this.attributes[name] = ""; else this.removeAttribute(name); },
    setAttribute(name, value) { this.attributes[name] = value; },
    append(...children) { this.children.push(...children); },
    replaceChildren() { this.children = []; },
  });
  const byId = new Map();
  const document = {
    createElement: node,
    getElementById(id) {
      if (!byId.has(id)) byId.set(id, node());
      return byId.get(id);
    },
  };
  let seconds = 0;
  class TestDate extends Date {
    static now() { return origin + seconds * 1000; }
  }
  const context = createContext({
    document, Date: TestDate, performance: {now: () => seconds * 1000},
    AbortSignal: {timeout() {}}, fetch: () => new Promise(() => {}),
    requestAnimationFrame() { return 1; }, cancelAnimationFrame() {},
  });
  runInContext(source, context);
  return {
    render(events, now, status = "running", sessionId = "demo", scope = "project") {
      seconds = now;
      context.state = {events, status, sessionId, scope, editor: {online: false}};
      runInContext("receive(state)", context);
      return {
        total: byId.get("run-time").hidden ? null : byId.get("run-time").textContent,
        status: byId.get("run-status").textContent,
        step: byId.get("steps").children[0]?.children.find((child) => child.className === "step-time muted"),
        label: byId.get("session-scope").textContent,
        note: byId.get("connection-note").textContent,
        frame: byId.get("frame").src,
      };
    },
    run(code) { return runInContext(code, context); },
    node(id) { return byId.get(id); },
  };
}

test("active steps tick, Agent gaps are distinct and final time freezes", () => {
  const {render} = monitor();
  const events = [{type: "run-started", kind: "agent", at: "2026-11-25T12:00:00.000001+00:00"}];
  assert.equal(render(events, 3).status, "等待 Agent 下一步");
  events.push({type: "step-started", stepIndex: 0, status: "running", at: at(18)});
  const active = render(events, 18.4);
  assert.equal(active.status, "运行中 · 第 1 步");
  assert.equal(active.total, "已运行 00:18");
  assert.equal(active.step.textContent, "+00:18 · 已执行 0.4 秒");
  assert.equal(render(events, 19).step.textContent, "+00:18 · 已执行 1.0 秒");
  events.push({type: "step-finished", stepIndex: 0, status: "passed", at: at(19)});
  assert.equal(render(events, 21).status, "等待 Agent 下一步");
  assert.equal(render(events, 21).step.textContent, "+00:18 · 耗时 1.0 秒");
  events.push({type: "run-finished", status: "passed", at: at(23)});
  assert.equal(render(events, 90, "passed").total, "总耗时 00:23");
  assert.equal(render(events, 110, "passed").total, "总耗时 00:23");
});

test("replay compresses only idle gaps, keeps the original timeline, and orders ties by sequence", () => {
  const {run} = monitor();
  assert.equal(run(`JSON.stringify(buildReplay([
    {type: "run-started", sequence: 1, at: "${at(0)}"},
    {type: "step-finished", sequence: 3, stepIndex: 0, at: "${at(15)}"},
    {type: "step-started", sequence: 2, stepIndex: 0, at: "${at(15)}"},
    {type: "run-finished", sequence: 4, at: "${at(22)}"},
  ], true).map(item => [item.event.sequence, item.raw, item.time]))`),
  "[[1,0,0],[2,15000,1000],[3,15000,1000],[4,22000,2000]]");
  assert.equal(run(`buildReplay([
    {type: "step-started", stepIndex: 0, at: "${at(0)}"},
    {type: "step-finished", stepIndex: 0, at: "${at(20)}"},
  ], true)[1].time`), 20000);
});

test("seek and pause show only recorded steps and never reuse a frame on another step", () => {
  const {render, run, node} = monitor();
  const events = [
    {type: "run-started", at: at(0)},
    {type: "step-started", stepIndex: 0, at: at(1), status: "running"},
    {type: "step-finished", stepIndex: 0, at: at(2), status: "passed", frame: "one.png"},
    {type: "step-started", stepIndex: 1, at: at(10), status: "running"},
    {type: "step-finished", stepIndex: 1, at: at(11), status: "passed"},
    {type: "run-finished", at: at(11), status: "passed"},
  ];
  render(events, 12, "passed", "history", "session");
  assert.equal(node("replay-controls").hidden, false);
  node("replay-toggle").handlers.click();
  assert.equal(node("replay-toggle").textContent, "暂停");
  assert.equal(node("steps").children.length, 0);
  run("seekReplay(2000)");
  assert.match(run("visibleFrame"), /one\.png/);
  run("seekReplay(3000)");
  assert.equal(run("visibleFrame"), "");
  assert.match(node("frame-caption").textContent, /未采集/);
  node("replay-toggle").handlers.click();
  assert.equal(node("replay-toggle").textContent, "继续播放");
  assert.equal(node("run-time").textContent, "总耗时 00:11");
  render([], 13, "waiting", "other", "session");
  assert.equal(node("replay-controls").hidden, true);
  assert.equal(run("visibleFrame"), "");
});

test("playback speed advances the recorded position without changing reported total", () => {
  const {render, run, node} = monitor();
  render([
    {type: "run-started", at: at(0)},
    {type: "step-started", stepIndex: 0, status: "running", at: at(1)},
    {type: "step-finished", stepIndex: 0, status: "passed", at: at(29)},
    {type: "run-finished", status: "passed", at: at(30)},
  ], 45, "passed", "demo-speed", "session");
  node("replay-toggle").handlers.click();
  run('get("replay-speed").value = "4"');
  run("playbackTick(47000)");
  assert.equal(node("replay-clock").textContent, "00:08 / 00:30");
  assert.equal(node("run-time").textContent, "总耗时 00:30");
  node("replay-toggle").handlers.click();
  run("playbackTick(50000)");
  assert.equal(node("replay-clock").textContent, "00:08 / 00:30");
});

test("gesture layer displays only a finite path on its reference frame", () => {
  const {render, run, node} = monitor();
  run('get("frame").complete = true; get("frame").naturalWidth = 640;');
  render([
    {type: "run-started", at: at(0)},
    {type: "step-finished", stepIndex: 0, id: "drag", frame: "before.png", status: "passed", at: at(2),
      gesture: {inputDispatched: true, released: true, points: [{x: .2, y: .5}, {x: .7, y: .7}]}},
  ], 3, "passed", "gesture", "session");
  assert.equal(node("gesture-path").attributes.points, "200,500 700,700");
  assert.equal(node("gesture-overlay").attributes.hidden, undefined);
  assert.match(node("frame-caption").textContent, /已派发的手势轨迹/);
  render([
    {type: "run-started", at: at(0)},
    {type: "step-finished", stepIndex: 0, id: "drag", frame: "before.png", at: at(2),
      gesture: {points: [{x: "not-a-point", y: .4}]}},
  ], 3, "failed", "invalid", "session");
  assert.equal(node("gesture-overlay").attributes.hidden, "");
});

test("a waiting fixed session has no inherited run details and a disconnect is distinguishable", () => {
  const {render, run} = monitor();
  const old = render([
    {type: "run-started", at: at(0)},
    {type: "step-finished", stepIndex: 0, frame: "frame.png", at: at(2)},
    {type: "run-finished", at: at(3)},
  ], 4, "failed", "old");
  assert.match(old.label, /项目最近记录/);
  assert.match(old.frame, /old/);
  const waiting = render([], 5, "waiting", "new", "session");
  assert.equal(waiting.status, "等待本次运行");
  assert.equal(waiting.label, "本次会话：new");
  assert.equal(waiting.step, undefined);
  assert.equal(waiting.total, null);
  assert.equal(run("visibleFrame"), "");
  run("watchUnreachable()");
  assert.equal(run('get("editor").textContent'), "Bridge 状态未知");
  assert.match(run('get("connection-note").textContent'), /^最后读取：/);
});

test("interrupted or untimed records do not invent an end time or leak another session's time", () => {
  const {render} = monitor();
  const events = [
    {type: "run-started", kind: "agent", at: at(0)},
    {type: "step-started", stepIndex: 0, status: "running", at: at(4)},
  ];
  const interrupted = render(events, 90, "interrupted");
  assert.equal(interrupted.total, "已记录耗时 00:04");
  assert.equal(interrupted.step.textContent, "+00:04");
  assert.equal(render([{type: "run-started", at: "invalid"}], 92, "running", "other").total, null);
  assert.equal(render([], 92, "waiting", null).total, null);
});
