(() => {
  "use strict";
  const themeControl = document.getElementById("theme");
  const themeKey = "ecoflow-board-theme";
  function applyTheme(value) {
    const theme = ["light", "dark"].includes(value) ? value : "system";
    if (theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
    themeControl.value = theme;
  }
  try { applyTheme(localStorage.getItem(themeKey)); } catch { applyTheme("system"); }
  themeControl.addEventListener("change", () => {
    applyTheme(themeControl.value);
    try {
      if (themeControl.value === "system") localStorage.removeItem(themeKey);
      else localStorage.setItem(themeKey, themeControl.value);
    } catch { /* The current page still works when browser storage is unavailable. */ }
  });

  const UNKNOWN = "—";
  const POLL_MS = 1000;
  const TIMEOUT_MS = 1500;
  const SILENCE_MS = 2500;
  const SAMPLE_STALE_SECONDS = 5;
  const board = document.querySelector(".board");
  const field = (id, value) => {
    const element = document.getElementById(id);
    if (element.textContent !== value) element.textContent = value;
  };
  const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
  const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
  const duration = (seconds) => {
    if (!isCount(seconds)) return UNKNOWN;
    const pad = (value) => String(value).padStart(2, "0");
    const minutes = Math.floor(seconds / 60);
    const clock = `${pad(minutes % 60)}:${pad(seconds % 60)}`;
    return seconds < 3600 ? clock : `${Math.floor(seconds / 3600)}:${clock}`;
  };
  const number = (value, digits = 1) => isNumber(value) ? value.toFixed(digits) : UNKNOWN;
  const record = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
  const ports = ["C1", "C2", "C3", "C4"];
  const directions = { in: "↓ 输入", out: "↑ 输出", idle: "空闲" };
  const labels = { live: "Live", stale: "Stale", waiting: "Waiting", offline: "Disconnected" };
  const messages = {
    live: "正在接收数据；未知值显示为 —。",
    stale: "数据已过期；下方保留值不是实时读数。",
    waiting: "等待设备数据；未知值显示为 —。",
    offline: "设备已离线；下方保留值不是实时读数。",
  };
  let snapshot = null;
  let receivedAt = 0;
  let requestElapsedSeconds = 0;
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

  function hasTelemetry(data) {
    const battery = record(data.battery);
    const percent = (value) => isNumber(value) && value >= 0 && value <= 100;
    if (isNumber(battery.temperature_c)) return true;
    if (percent(battery.soc_percent) || percent(battery.charge_limit_percent)) return true;
    if (Number.isInteger(battery.state_code) && battery.state_code >= 0 && battery.state_code <= 0xFFFFFFFF) return true;
    const totals = record(data.totals);
    if (isNumber(totals.input_w) || isNumber(totals.output_w)) return true;
    return ports.some((port) => {
      const value = record(record(data.ports)[port]);
      return [value.watts, value.volts, value.amps].some(isNumber);
    });
  }

  function renderValues(data) {
    const battery = record(data.battery);
    const totals = record(data.totals);
    field("soc", number(battery.soc_percent));
    field("charge-limit", number(battery.charge_limit_percent));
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
    field("updated", new Date().toLocaleTimeString("zh-CN", { hour12: false }));
  }

  function renderStatus() {
    const elapsed = receivedAt ? Math.max(0, Date.now() - receivedAt) : 0;
    let freshness = snapshot ? snapshot.freshness : "waiting";
    if (!Object.hasOwn(labels, freshness)) freshness = "stale";
    const reportedAge = snapshot?.sample_age_seconds;
    const age = isNumber(reportedAge) && reportedAge >= 0 ? reportedAge + requestElapsedSeconds + elapsed / 1000 : null;
    if (freshness === "live" && (snapshot.connection !== "connected" || age === null || age > SAMPLE_STALE_SECONDS || !hasTelemetry(snapshot))) freshness = "stale";
    if (transportError || (receivedAt && elapsed > SILENCE_MS)) freshness = "stale";
    board.dataset.freshness = freshness;
    field("temperature", freshness === "live" ? number(record(snapshot?.battery).temperature_c, 0) : UNKNOWN);
    const status = transportError ? "Disconnected" : freshness === "stale" && age !== null ? `Stale · ${Math.floor(age)}s` : labels[freshness];
    field("freshness", status);
    field("notice", transportError || messages[freshness]);
    document.getElementById("sample-age-row").hidden = freshness === "live";
    field("sample-age", age === null || freshness === "live" ? UNKNOWN : `${Math.floor(age)} 秒`);
    field("session-elapsed", duration(snapshot?.session_elapsed_seconds));
    field("monitored-total", duration(snapshot?.monitored_total_seconds));
    const recordingKnown = freshness === "live" && typeof snapshot.recording === "boolean";
    const recording = recordingKnown ? (snapshot.recording ? "on" : "off") : "unknown";
    document.getElementById("recording").dataset.recording = recording;
    const recordingParts = [`REC ${recordingKnown ? recording : UNKNOWN}`];
    if (recording === "on") {
      const seconds = snapshot.recording_elapsed_seconds;
      if (isCount(seconds)) recordingParts.push(duration(seconds));
      const bytes = snapshot.recording_bytes;
      if (isCount(bytes)) {
        const count = BigInt(bytes);
        let size = `${bytes} B`;
        for (const [scale, unit] of [[1000000000n, "GB"], [1000000n, "MB"], [1000n, "KB"]]) {
          if (count >= scale) {
            const tenths = (count * 10n + scale / 2n) / scale;
            const decimal = tenths % 10n;
            size = `${tenths / 10n}${decimal ? `.${decimal}` : ""} ${unit}`;
            break;
          }
        }
        recordingParts.push(size);
      }
    }
    field("recording", recordingParts.join(" · "));
    const code = record(snapshot?.battery).state_code;
    // 0 was confirmed with every input/output unplugged; 1/2 match the CMS enum.
    // Never present a retained state as a current idle/charging/discharging state.
    let discharge = `Discharging × ${isCount(snapshot?.discharge_count) ? snapshot.discharge_count : UNKNOWN}`;
    discharge += ` · Total ${duration(snapshot?.discharge_total_seconds)}`;
    field("discharge-summary", discharge);
    const state = freshness === "live" ? ({ 0: "空闲", 1: "放电", 2: "充电" }[code] || "未知状态") : labels[freshness];
    field("battery-state", Number.isInteger(code) ? `${state} · 原码 ${code}` : UNKNOWN);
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
      const completed = Date.now();
      if (controller.signal.aborted || completed - started >= TIMEOUT_MS) throw new Error("timeout");
      snapshot = data;
      receivedAt = completed;
      requestElapsedSeconds = Math.max(0, completed - started) / 1000;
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
