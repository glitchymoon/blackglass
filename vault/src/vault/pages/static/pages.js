"use strict";

// Waiting page: look at the current page quietly and move only when it has changed, so that
// nothing on screen jumps or loses focus in the meantime.
const waiting = document.getElementById("waiting");
if (waiting) {
  const offline = document.getElementById("offline");
  let failures = 0;
  const look = async () => {
    try {
      const response = await fetch("/review", {
        cache: "no-store",
        signal: AbortSignal.timeout(10000),
      });
      offline.hidden = response.ok;
      // The vault answered that this browser may not look, which asking again cannot change.
      if (response.status >= 400 && response.status < 500) {
        failures = Infinity;
      } else if (!response.ok) {
        failures += 1;
      }
      if (response.ok) {
        const html = await response.text();
        // Half a page can still parse, and would look like a vault that is fine.
        if (!html.trimEnd().endsWith("</html>")) throw new Error("cut off");
        const next = new DOMParser().parseFromString(html, "text/html");
        failures = 0;
        if (next.getElementById("waiting")?.dataset.status !== waiting.dataset.status) {
          location.replace("/review");
          return;
        }
      }
    } catch {
      failures += 1;
      offline.hidden = false;
    }
    if (failures < 20) {
      setTimeout(look, 3000);
    } else {
      offline.hidden = true;
      document.getElementById("stopped").hidden = false;
    }
  };
  setTimeout(look, 3000);
}

// Review page: the highlights are drawn by the server, so they stop matching an edited text.
const editor = document.getElementById("text");
if (editor) {
  const stale = document.getElementById("stale");
  const loaded = editor.defaultValue.replace(/\r\n?/g, "\n");
  const compare = () => {
    stale.hidden = editor.value === loaded;
  };
  editor.addEventListener("input", compare);
  compare();
}

const drill = document.getElementById("drill");
if (drill) {
  const button = drill.querySelector("button");
  const result = document.getElementById("drill-result");
  const show = (state, message) => {
    result.dataset.state = state;
    result.textContent = message;
  };
  drill.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    show("running", "Testing. This takes a few seconds.");
    try {
      const response = await fetch(drill.getAttribute("action"), {
        method: "POST",
        body: new URLSearchParams({ csrf: drill.elements.csrf.value }),
        signal: AbortSignal.timeout(20000),
      });
      const blocked = response.ok ? (await response.json()).blocked : undefined;
      if (blocked === true) {
        show("blocked", "Blocked. Both attempts to reach the internet failed.");
      } else if (blocked === false) {
        show("open", "Not blocked: this vault can reach the internet");
      } else {
        show("unknown", "Could not run the test");
      }
    } catch {
      show("unknown", "Could not run the test");
    }
    button.disabled = false;
  });
  button.disabled = false;
}
