"use strict";

// Runs pages.js against a stand-in for the browser and prints what the employee would see.
const fs = require("node:fs");
const vm = require("node:vm");

const [script, scenario] = [process.argv[2], JSON.parse(fs.readFileSync(0, "utf8"))];

const element = (props) => ({
  dataset: {},
  hidden: false,
  textContent: "",
  listeners: {},
  addEventListener(type, listener) {
    this.listeners[type] = listener;
  },
  ...props,
});

const reply = ({ status, body }) => ({
  ok: status === 200,
  status,
  text: async () => {
    if (body === null) throw new TypeError("cut off");
    return body;
  },
  json: async () => JSON.parse(body),
});

const elements = {};
const requests = [];
const moves = [];
const timers = [];
const replies = [...(scenario.replies ?? [])];
const statusOf = (html) => /data-status="(\w+)"/.exec(html)?.[1];

if (scenario.page === "drill") {
  const button = element({ disabled: true });
  elements.drill = element({
    elements: { csrf: { value: "token" } },
    querySelector: () => button,
    getAttribute: () => "/review/drill",
  });
  elements["drill-result"] = element({});
}
if (scenario.page === "review") {
  elements.text = element({ defaultValue: scenario.loaded, value: scenario.shown });
  elements.stale = element({ hidden: true });
}
if (scenario.page === "waiting") {
  elements.waiting = element({ dataset: { status: statusOf(scenario.html) } });
  elements.offline = element({ hidden: true });
  elements.stopped = element({ hidden: true });
}

vm.runInNewContext(fs.readFileSync(script, "utf8"), {
  AbortSignal,
  URLSearchParams,
  document: { getElementById: (id) => elements[id] ?? null },
  location: { replace: (address) => moves.push(address) },
  setTimeout: (callback) => timers.push(callback),
  fetch: async (url, options) => {
    requests.push({ url, method: options.method ?? "GET", body: String(options.body ?? "") });
    const next = replies.shift();
    if (next === null) throw new TypeError("network down");
    return reply(next);
  },
  DOMParser: class {
    parseFromString(html) {
      const status = statusOf(html);
      return { getElementById: () => (status ? { dataset: { status } } : null) };
    }
  },
});

async function main() {
  const seen = [];
  if (scenario.page === "drill") {
    const button = elements.drill.querySelector();
    const result = elements["drill-result"];
    seen.push({ disabled: button.disabled, message: result.textContent });
    const done = elements.drill.listeners.submit({ preventDefault: () => seen.push("stayed") });
    seen.push({ disabled: button.disabled, message: result.textContent });
    await done;
    seen.push({ disabled: button.disabled, message: result.textContent });
  }
  if (scenario.page === "review") {
    seen.push(elements.stale.hidden);
    for (const value of scenario.typed) {
      elements.text.value = value;
      elements.text.listeners.input();
      seen.push(elements.stale.hidden);
    }
  }
  if (scenario.page === "waiting") {
    while (timers.length && replies.length) {
      await timers.shift()();
      seen.push({ moves: moves.length, offline: !elements.offline.hidden });
    }
    seen.push({ pending: timers.length, stopped: !elements.stopped.hidden });
  }
  process.stdout.write(JSON.stringify({ seen, requests, moves }));
}

main();
