"use strict";

(() => {
  const el = (id) => document.getElementById(id);
  const panel = el("live-preview");
  const canvas = el("live-canvas");
  let enabled = false, skipped = false, cursor = 0, request = null;
  let nextPoll = null, expiration = null, shown = null, lastAction = "";
  let previousEvidence = "";
  const maxAge = 250;
  const reasons = {
    vision_not_allowed: "画面读取未授权",
    vision_preview_unavailable: "本会话没有进行中的实时预览",
    game_view_application_background: "Unity 不在前台，实时预览已停止",
    game_view_not_focused: "主 Game 标签未聚焦",
    game_view_paused: "Unity 已暂停",
    game_view_editor_busy: "Unity 正在更新",
    not_in_play_mode: "不在 Play Mode",
    pointer_device_changed: "指针已被其他设备接管",
    gesture_context_changed: "场景或视口已变化",
    gesture_frame_stalled: "玩家帧停顿",
    vision_control_observation_timeout: "长时间没有新的有效观察",
    vision_target_lost: "目标不可见",
    duration_elapsed: "达到配置的保持时限",
  };

  function put(id, message) {
    const node = el(id);
    if (node.textContent !== message) node.textContent = message;
  }

  function hideFrame(message) {
    clearTimeout(expiration);
    shown = null;
    canvas.hidden = true;
    el("live-placeholder").hidden = false;
    put("live-status", message);
    put("live-clock", "当前没有可用的实时画面");
  }

  const running = () => enabled && !skipped && !document.hidden;
  const inRange = (x, min, max) => Number.isFinite(x) && x >= min && x <= max;
  const whole = (x, min, max) => Number.isSafeInteger(x) && inRange(x, min, max);

  function validMeta(meta, bytes) {
    return meta && whole(meta.width, 1, 640) && whole(meta.height, 1, 640)
      && whole(meta.id, cursor + 1, Number.MAX_SAFE_INTEGER)
      && whole(meta.epoch, 1, Number.MAX_SAFE_INTEGER)
      && inRange(meta.ageMs, 0, maxAge) && bytes.length === meta.width * meta.height * 4;
  }

  function validAction(meta) {
    const action = meta.action;
    return action?.delivery === "queued" && ["begin", "update"].includes(action.command)
      && whole(action.frameId, 1, meta.id) && action.epoch === meta.epoch
      && inRange(action.x, 0, 1) && inRange(action.y, 0, 1) ? action : null;
  }

  function draw(meta, bytes, transit) {
    if (!validMeta(meta, bytes)) throw new Error("invalid frame");
    cursor = meta.id;
    const age = meta.ageMs + transit;
    if (age >= maxAge) { hideFrame("画面已过期 · 等待新帧"); return; }
    if (canvas.width !== meta.width || canvas.height !== meta.height) {
      canvas.width = meta.width;
      canvas.height = meta.height;
    }
    const context = canvas.getContext("2d");
    if (!context) throw new Error("canvas unavailable");
    context.putImageData(new ImageData(bytes, meta.width, meta.height), 0, 0);
    const action = validAction(meta);
    if (action && action.frameId === meta.id) {
      context.beginPath();
      context.arc(action.x * (meta.width - 1), action.y * (meta.height - 1), 6, 0, Math.PI * 2);
      context.lineWidth = 4;
      context.strokeStyle = "#151a22";
      context.stroke();
      context.lineWidth = 2;
      context.strokeStyle = "#ffe332";
      context.stroke();
    }
    if (action) {
      const key = `${action.epoch}:${action.frameId}`;
      const detected = action.rule === "roi-template" && inRange(action.score, 0, 1)
        ? `局部模板命中（${(action.score * 100).toFixed(1)}%）` : "上游视觉观察";
      const command = action.command === "begin" ? "按住" : "更新拖动";
      if (lastAction !== key) {
        lastAction = key;
        const row = document.createElement("li");
        row.textContent = `#${action.frameId} · ${detected} → ${command}（${action.x.toFixed(2)}，${action.y.toFixed(2)}） · 已送入输入队列`;
        const list = el("live-actions");
        list.prepend(row);
        while (list.childElementCount > 18) list.lastElementChild.remove();
      }
      put("live-delivery", action.frameId === meta.id
        ? "已送入输入队列 · 游戏响应未验证"
        : "当前画面未与最近动作同帧 · 仅保留时间线，不叠加落点");
    }
    if (meta.controlState === "ended") put("live-delivery", meta.controlReason
      ? `控制已结束 · ${reasons[meta.controlReason] || meta.controlReason} · 游戏响应未验证`
      : "控制已结束；输入队列记录不等于游戏响应。");
    if (meta.controlState === "releasing") put("live-delivery", "正在释放指针；等待游戏证据。");
    if (!action && !meta.controlState) put("live-delivery", "当前没有可配对的派发记录");
    put("live-status", "正在接收实时画面");
    const checked = new Date().toLocaleTimeString("zh-CN", {hour12: false});
    put("live-clock", `帧 #${meta.id} · 接收于 ${checked} · 帧龄约 ${Math.ceil(age)} ms`);
    canvas.hidden = false;
    el("live-placeholder").hidden = true;
    shown = meta.id;
    clearTimeout(expiration);
    expiration = setTimeout(() => hideFrame("画面已过期 · 等待新帧"), maxAge - age);
  }

  async function pollLive() {
    nextPoll = null;
    if (!running() || request) return;
    const abort = new AbortController();
    request = abort;
    const started = performance.now();
    const deadline = setTimeout(() => abort.abort(), 1000);
    try {
      const response = await fetch(`live-frame?after=${cursor}`, {cache: "no-store", signal: abort.signal});
      if (!response.ok) throw new Error("unavailable");
      const header = response.headers.get("X-Watch-Frame");
      if (header) {
        const bytes = new Uint8ClampedArray(await response.arrayBuffer());
        if (running() && !abort.signal.aborted) draw(JSON.parse(header), bytes, performance.now() - started);
      } else {
        const {code} = await response.json();
        if (running() && !abort.signal.aborted && code !== "no_new_frame")
          hideFrame(reasons[code] || "暂时无法读取实时画面");
      }
    } catch {
      if (running() && !shown) hideFrame("暂时无法读取实时画面");
    } finally {
      clearTimeout(deadline);
      request = null;
      if (running()) nextPoll = setTimeout(pollLive, 110);
    }
  }

  function sync() {
    if (!running()) {
      clearTimeout(nextPoll);
      nextPoll = null;
      request?.abort();
      hideFrame("预览暂未显示");
    } else if (!request && nextPoll === null) {
      void pollLive();
    }
  }

  document.addEventListener("visibilitychange", sync);
  function skip(value) { skipped = value; sync(); }
  if ("oncontentvisibilityautostatechange" in panel) {
    panel.addEventListener("contentvisibilityautostatechange", (event) => skip(event.skipped));
  } else if (typeof IntersectionObserver === "function") {
    const observer = new IntersectionObserver(([entry]) => skip(!entry.isIntersecting), {rootMargin: "200px"});
    observer.observe(panel);
  }
  globalThis.realtimeWatch = {
    setEnabled(value) {
      if (enabled === value) return;
      enabled = value;
      panel.hidden = !enabled;
      sync();
    },
    setEvidence(value) {
      const rows = Array.isArray(value) ? value.slice(-24) : [];
      const signature = JSON.stringify(rows);
      if (signature === previousEvidence) return;
      previousEvidence = signature;
      el("vision-record").hidden = rows.length === 0;
      const items = [];
      for (const row of rows) {
        const li = document.createElement("li");
        if (row.type === "ready") li.textContent = "视觉控制已就绪";
        else if (row.type === "dispatch") li.textContent = `帧 #${row.frameId} · ${row.command === "begin" ? "按住" : "更新拖动"} · 已送入输入队列`;
        else li.textContent = `运行结束：${reasons[row.reason] || row.reason} · ${row.releaseQueued ? "松手已排队" : "未记录松手排队"} · ${row.deviceRemoved ? "设备已移除" : "未确认设备移除"}`;
        items.push(li);
      }
      el("vision-record-actions").replaceChildren(...items);
    },
  };
})();
