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

  const languageControl = document.getElementById("language");
  const languageKey = "ecoflow-board-language";
  const english = {
  "RAPID Pro · 电源面板": "RAPID Pro · Power board",
  "电源实时面板": "Live power board",
  "DEMO · 示例": "DEMO · Sample data",
  "正在获取快照；未知值显示为 —。": "Fetching snapshot; unknown values appear as —.",
  "电池与总功率": "Battery and total power",
  "电量": "Battery",
  "电池温度": "Battery temperature",
  "电池状态": "Battery state",
  "充电上限": "Charge limit",
  "总输入": "Total input",
  "总输出": "Total output",
  "USB-C 端口": "USB-C ports",
  "Session · 本次运行": "Session",
  "Monitored · 累计监测": "Monitored",
  "连接": "Connection",
  "记录": "Recording",
  "历史 · 七天": "History · 7 days",
  "历史空白表示未监测": "History gaps mean unmonitored",
  "已开启": "On",
  "已关闭": "Off",
  "写入失败": "Failed",
  "数据年龄": "Sample age",
  "快照更新": "Snapshot updated",
  "每秒刷新 · 只读监测": "Refreshes every second · Read-only monitoring",
  "主题": "Theme",
  "语言": "Language",
  "跟随系统": "System",
  "浅色": "Light",
  "深色": "Dark",
  "请启用 JavaScript 以获取实时数据。": "Enable JavaScript to receive live data.",
  "电压": "Voltage",
  "电流": "Current",
  "↓ 输入": "↓ Input",
  "↑ 输出": "↑ Output",
  "空闲": "Idle",
  "放电": "Discharging",
  "充电": "Charging",
  "未知状态": "Unknown state",
  "已连接": "Connected",
  "连接中": "Connecting",
  "未连接": "Disconnected",
  "正在接收数据；未知值显示为 —。": "Receiving data; unknown values appear as —.",
  "数据已过期；下方保留值不是实时读数。": "Data is stale; retained values below are not live readings.",
  "等待设备数据；未知值显示为 —。": "Waiting for device data; unknown values appear as —.",
  "设备已离线；下方保留值不是实时读数。": "Device is offline; retained values below are not live readings.",
  "快照请求超时；下方保留值不是实时读数。": "Snapshot request timed out; retained values below are not live readings.",
  "快照连接中断或数据无效；下方保留值不是实时读数。": "Snapshot connection interrupted or invalid data; retained values below are not live readings.",
  "浏览器网络已断开；下方保留值不是实时读数。": "Browser is offline; retained values below are not live readings.",
  "原码": "Code",
  "秒": "s"
};
  let language = "zh-CN";
  try { language = localStorage.getItem(languageKey) === "en" ? "en" : "zh-CN"; } catch {}
  const t = (text) => language === "en" ? (english[text] || text) : text;
  function applyLanguage() {
    document.documentElement.lang = language;
    languageControl.value = language;
    document.querySelectorAll("[data-i18n]").forEach((element) => {
      element.textContent = t(element.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-aria]").forEach((element) => {
      element.setAttribute("aria-label", t(element.dataset.i18nAria));
    });
  }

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
      <dl><div><dt data-i18n="电压">电压</dt><dd><span id="${port}-volts">—</span> V</dd></div>
      <div><dt data-i18n="电流">电流</dt><dd><span id="${port}-amps">—</span> A</dd></div></dl>`;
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
      field(`${port}-direction`, t(directions[direction] || UNKNOWN));
      field(`${port}-watts`, number(isNumber(value.watts) ? Math.abs(value.watts) : null));
      field(`${port}-volts`, number(value.volts));
      field(`${port}-amps`, number(value.amps, 2));
    }
    field("connection", t({ connected: "已连接", connecting: "连接中", disconnected: "未连接" }[data.connection] || UNKNOWN));
    field("updated", new Date(receivedAt || Date.now()).toLocaleTimeString(language, { hour12: false }));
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
    field("notice", t(transportError || messages[freshness]));
    document.getElementById("sample-age-row").hidden = freshness === "live";
    field("sample-age", age === null || freshness === "live" ? UNKNOWN : `${Math.floor(age)} ${t("秒")}`);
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
    const history = record(snapshot?.history);
    const historyKnown = !transportError && receivedAt && elapsed <= SILENCE_MS && typeof history.enabled === "boolean";
    let historyText = historyKnown ? t(history.error ? "写入失败" : history.enabled ? "已开启" : "已关闭") : UNKNOWN;
    if (historyKnown && isCount(history.bytes)) historyText += ` · ${history.bytes.toLocaleString(language)} B`;
    field("history", historyText);
    const code = record(snapshot?.battery).state_code;
    // 0 was confirmed with every input/output unplugged; 1/2 match the CMS enum.
    // Never present a retained state as a current idle/charging/discharging state.
    let discharge = `Discharging × ${isCount(snapshot?.discharge_count) ? snapshot.discharge_count : UNKNOWN}`;
    discharge += ` · Total ${duration(snapshot?.discharge_total_seconds)}`;
    field("discharge-summary", discharge);
    const state = freshness === "live" ? ({ 0: "空闲", 1: "放电", 2: "充电" }[code] || "未知状态") : labels[freshness];
    field("battery-state", Number.isInteger(code) ? `${t(state)} · ${t("原码")} ${code}` : UNKNOWN);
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
  applyLanguage();
  languageControl.addEventListener("change", () => {
    language = languageControl.value === "en" ? "en" : "zh-CN";
    try { localStorage.setItem(languageKey, language); } catch {}
    applyLanguage();
    if (snapshot) renderValues(snapshot);
    renderStatus();
  });
  poll();
})();
