const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const test = require("node:test");
const {createContext, runInContext} = require("node:vm");

const source = readFileSync(join(__dirname, "../unityctl/watch_assets/watch-live.js"), "utf8");

function browser(packets) {
  const nodes = new Map(), draws = [], requests = [], timers = new Map(), handlers = new Map();
  let id = 0;
  function element() {
    const children = [];
    return {
      children, textContent: "", hidden: true,
      addEventListener(name, fn) { handlers.set(name, fn); },
      prepend(x) { children.unshift(x); }, replaceChildren(...items) { children.splice(0, children.length, ...items); },
      get childElementCount() { return children.length; },
      get lastElementChild() { return {remove: () => children.pop()}; },
      getContext() { return {putImageData() { draws.push("pixels"); }, beginPath() {}, arc() { draws.push("marker"); }, stroke() {}}; },
    };
  }
  const document = {
    hidden: false, createElement: element, addEventListener: (name, fn) => handlers.set(name, fn),
    getElementById(name) { if (!nodes.has(name)) nodes.set(name, element()); return nodes.get(name); },
  };
  const ctx = createContext({
    document, performance: {now: () => 0}, AbortController, ImageData: class {},
    setTimeout(fn, delay) { const handle = ++id; timers.set(handle, {fn, delay}); return handle; },
    clearTimeout: (key) => timers.delete(key),
    async fetch(url) {
      requests.push(url);
      const packet = packets.shift();
      if (packet.meta) return {ok: true, headers: {get: () => JSON.stringify(packet.meta)},
        arrayBuffer: async () => new Uint8Array(16).buffer};
      return {ok: true, headers: {get: () => null}, json: async () => ({code: packet.code})};
    },
  });
  runInContext(source, ctx);
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  return {ctx, requests, draws, document, handlers, timers, settle, nodes,
    async tick(delay) {
      const [key, timer] = [...timers].find(([, t]) => t.delay === delay);
      timers.delete(key);
      timer.fn();
      await settle();
    }};
}

const frame = (id, action, epoch = 2, ageMs = 40) => ({id, epoch, width: 2, height: 2, ageMs, action});
const move = (frameId, epoch = 2) => ({command: "update", delivery: "queued", frameId, epoch, x: .4, y: .6});

test("live frame paints only an exact aligned marker and keeps other actions on the timeline", async () => {
  const m = browser([{meta: frame(7, move(6))}, {meta: frame(8, move(8))}, {meta: frame(9, move(9, 3))}]);
  m.ctx.realtimeWatch.setEnabled(true);
  await m.settle();
  assert.deepEqual(m.draws, ["pixels"]);
  assert.equal(m.nodes.get("live-actions").children.length, 1);
  await m.tick(110);
  assert.deepEqual(m.draws, ["pixels", "pixels", "marker"]);
  await m.tick(110);
  assert.deepEqual(m.draws, ["pixels", "pixels", "marker", "pixels"]);
  assert.equal(m.nodes.get("live-actions").children.length, 2);
});

test("stale pixels disappear and a background page makes no further reads", async () => {
  const m = browser([{meta: frame(7, move(7))}, {code: "no_new_frame"}]);
  m.ctx.realtimeWatch.setEnabled(true);
  await m.settle();
  assert.equal(m.nodes.get("live-canvas").hidden, false);
  await m.tick(110);
  await m.tick(210);
  assert.equal(m.nodes.get("live-canvas").hidden, true);
  assert.match(m.nodes.get("live-status").textContent, /过期/);
  m.document.hidden = true;
  m.handlers.get("visibilitychange")();
  assert.equal(m.timers.size, 0);
  assert.equal(m.requests.length, 2);
});
