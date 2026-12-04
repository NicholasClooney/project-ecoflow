(() => {
  "use strict";
  const UNKNOWN = "—";
  const POLL_MS = 1000;
  const TIMEOUT_MS = 1500;
  const SILENCE_MS = 2500;
  const SAMPLE_STALE_SECONDS = 5;
  const board = document.querySelector(".board");
  const field = (id, value) => { document.getElementById(id).textContent = value; };
  const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
  const number = (value, digits = 1) => isNumber(value) ? value.toFixed(digits) : UNKNOWN;
  const record = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
  const ports = ["C1", "C2", "C3", "C4"];
  const directions = { in: "↓ 输入", out: "↑ 输出", idle: "空闲" };
  const labels = { live: "实时", stale: "数据过期", waiting: "等待数据", offline: "设备离线" };
  const messages = {
    live: "正在接收数据；未知值显示为 —。",
    stale: "数据已过期；下方保留值不是实时读数。",
    waiting: "等待设备数据；未知值显示为 —。",
    offline: "设备已离线；下方保留值不是实时读数。",
  };
  let snapshot = null;
  let receivedAt = 0;
  let transportError = "";
  let active = null;

  document.getElementById("demo").hidden = new URLSearchParams(location.search).get("demo") !== "1";
  for (const port of ports) {
    const element = document.createElement("article");
    element.className = "port";
    element.id = port;
    element.innerHTML = `<header><h3>${port}</h3><span class="direction" id="${port}-direction">—</span></header>
      <p class="watts"><span id="${port}-watts">—</span><span class="unit">W</span></p>
      <dl><div><dt>电压</dt><dd><span id="${port}-volts">—</span> V</dd></div>
      <div><dt>电流</dt><dd><span id="${port}-amps">—</span> A</dd></div></dl>`;
    document.getElementById("ports").append(element);
  }

  function renderValues(data) {
    const battery = record(data.battery);
    const totals = record(data.totals);
    field("soc", number(battery.soc_percent));
    field("charge-limit", number(battery.charge_limit_percent));
    // Same CMS enum mapping as board_view.render_board; never infer from power.
    const state = { 1: "放电", 2: "充电" }[battery.state_code] || "未知状态";
    field("battery-state", Number.isInteger(battery.state_code) ? `${state} · 原码 ${battery.state_code}` : UNKNOWN);
    document.getElementById("battery-fill").style.width = `${isNumber(battery.soc_percent) ? Math.max(0, Math.min(100, battery.soc_percent)) : 0}%`;
    field("total-input", number(totals.input_w));
    field("total-output", number(totals.output_w));
    for (const port of ports) {
      const value = record(record(data.ports)[port]);
      const direction = Object.hasOwn(directions, value.direction) ? value.direction : "unknown";
      document.getElementById(port).dataset.direction = direction;
      field(`${port}-direction`, directions[direction] || UNKNOWN);
      field(`${port}-watts`, number(isNumber(value.watts) ? Math.abs(value.watts) : null));
      field(`${port}-volts`, number(value.volts));
      field(`${port}-amps`, number(value.amps, 2));
    }
    field("connection", { connected: "已连接", connecting: "连接中", disconnected: "未连接" }[data.connection] || UNKNOWN);
    field("recording", typeof data.recording === "boolean" ? (data.recording ? "记录中" : "未记录") : UNKNOWN);
    field("updated", new Date().toLocaleTimeString("zh-CN", { hour12: false }));
  }

  function renderStatus() {
    const elapsed = receivedAt ? Math.max(0, Date.now() - receivedAt) : 0;
    let freshness = snapshot ? snapshot.freshness : "waiting";
    if (!Object.hasOwn(labels, freshness)) freshness = "stale";
    const age = snapshot?.sample_age_seconds;
    if (freshness === "live" && (!isNumber(age) || age < 0 || age + elapsed / 1000 > SAMPLE_STALE_SECONDS)) freshness = "stale";
    if (transportError || (receivedAt && elapsed > SILENCE_MS)) freshness = "stale";
    board.dataset.freshness = freshness;
    field("freshness", labels[freshness]);
    field("notice", transportError || messages[freshness]);
    field("sample-age", isNumber(age) && age >= 0 ? `${(age + elapsed / 1000).toFixed(1)} 秒` : UNKNOWN);
  }

  async function poll() {
    if (active) return;
    const started = Date.now();
    const controller = new AbortController();
    active = controller;
    const timeout = setTimeout(() => {
      transportError = "快照请求超时；下方保留值不是实时读数。";
      renderStatus();
      controller.abort();
    }, TIMEOUT_MS);
    try {
      const response = await fetch("./api/snapshot", { cache: "no-store", signal: controller.signal });
      if (!response.ok) throw new Error("HTTP");
      const data = await response.json();
      if (!data || typeof data !== "object" || Array.isArray(data) || !Object.hasOwn(labels, data.freshness)) throw new Error("snapshot");
      if (controller.signal.aborted) return;
      snapshot = data;
      receivedAt = Date.now();
      transportError = "";
      renderValues(data);
    } catch {
      transportError = "快照连接中断或数据无效；下方保留值不是实时读数。";
    } finally {
      clearTimeout(timeout);
      active = null;
      renderStatus();
      setTimeout(poll, Math.max(0, POLL_MS - (Date.now() - started)));
    }
  }
  window.addEventListener("offline", () => {
    transportError = "浏览器网络已断开；下方保留值不是实时读数。";
    active?.abort();
    renderStatus();
  });
  // Reassess immediately after a suspended/background tab resumes.
  document.addEventListener("visibilitychange", renderStatus);
  setInterval(renderStatus, 250);
  poll();
})();
