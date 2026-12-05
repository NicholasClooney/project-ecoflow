// Execute the shipped browser script with a data-only DOM, clock and fetch.
// No real network or browser profile is used.
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const assert = require("node:assert/strict");
const actions = JSON.parse(fs.readFileSync(0, "utf8"));
const assets = process.argv[2];
const elements = new Map();
const timers = new Map();
const intervals = [];
const windowEvents = {};
const documentEvents = {};
let now = 10000;
let timerId = 0;
let nextSnapshot;

function element(id) {
  const value = {
    dataset: {}, style: {}, hidden: false, textContent: "", value: "",
    events: {},
    addEventListener(name, callback) { this.events[name] = callback; },
    append(child) { elements.set(child.id, child); },
    set innerHTML(html) { registerIds(html); },
  };
  if (id) elements.set(id, value);
  return value;
}
function registerIds(html) {
  for (const match of html.matchAll(/\bid="([^"]+)"/g)) element(match[1]);
}
registerIds(fs.readFileSync(path.join(assets, "index.html"), "utf8"));
const board = element();
const context = {
  document: {
    documentElement: element(),
    getElementById(id) { assert(elements.has(id), `Missing element ${id}`); return elements.get(id); },
    querySelector(selector) { assert.equal(selector, ".board"); return board; },
    querySelectorAll() { return []; },
    createElement() { return element(); },
    addEventListener(name, callback) { documentEvents[name] = callback; },
  },
  window: { addEventListener(name, callback) { windowEvents[name] = callback; } },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  location: { search: "" }, URLSearchParams, AbortController,
  Date: class extends Date { static now() { return now; } },
  setTimeout(callback, delay) { timers.set(++timerId, { callback, delay }); return timerId; },
  clearTimeout(id) { timers.delete(id); },
  setInterval(callback) { intervals.push(callback); },
  async fetch(url, options) {
    assert.equal(url, "./api/snapshot");
    assert.equal(options.cache, "no-store");
    assert.notEqual(nextSnapshot, undefined, "Unexpected poll");
    const data = nextSnapshot;
    nextSnapshot = undefined;
    return { ok: true, async json() { return data; } };
  },
};

(async () => {
  const output = [];
  for (let index = 0; index < actions.length; index++) {
    const action = actions[index];
    now += action.advance_ms || 0;
    if (Object.hasOwn(action, "snapshot")) {
      nextSnapshot = action.snapshot;
      if (!index) vm.runInNewContext(fs.readFileSync(path.join(assets, "board.js"), "utf8"), context);
      else {
        const entry = [...timers].find(([, timer]) => timer.delay <= 1000);
        assert(entry, "Poll must be scheduled");
        timers.delete(entry[0]);
        entry[1].callback();
      }
      await new Promise(setImmediate);
    } else if (action.language) {
      elements.get("language").value = action.language;
      elements.get("language").events.change();
    } else if (action.event) {
      (windowEvents[action.event] || documentEvents[action.event])();
    } else {
      for (const callback of intervals) callback();
    }
    output.push({ history: elements.get("history").textContent, recording: elements.get("recording").textContent,
                  recording_state: elements.get("recording").dataset.recording,
                  freshness: board.dataset.freshness,
                  battery_state: elements.get("battery-state").textContent,
                  discharge_summary: elements.get("discharge-summary").textContent,
                  session_elapsed: elements.get("session-elapsed").textContent,
                  monitored_total: elements.get("monitored-total").textContent,
                  temperature: elements.get("temperature").textContent,
                  language: context.document.documentElement.lang,
                  connection: elements.get("connection").textContent,
                  soc: elements.get("soc").textContent });
  }
  process.stdout.write(JSON.stringify(output));
})().catch(error => { console.error(error); process.exitCode = 1; });
