// Vulcan HUD: the command center. Talks to the bridge over /ws (protocol:
// docs/architecture/bridge_protocol.md) and reads the read-only /hud/* endpoints.
//
// Modules (js/): core (helpers, bus, state, preferences), link (the WebSocket), opstate (the
// operating state and AI core), approvals, notify, palette, nav, and one file per view in
// js/views/. The backend decides and enforces everything; the HUD shows it and sends choices.

import { $, bus, clockTime, prefs, store, toast } from "./js/core.js";
import { connect } from "./js/link.js";
import "./js/opstate.js";
import "./js/approvals.js";
import { stopAll } from "./js/stop.js";
import { focusInput, newConversation, sendMessage } from "./js/views/assistant.js";
import { selectWorkflow, startGoal } from "./js/views/workflows.js";
import { reflect } from "./js/views/agents.js";
import { searchMemory } from "./js/views/memory.js";
import "./js/views/capabilities.js";
import "./js/views/monitor.js";
import "./js/views/activity.js";
import { setSpeakOn, toggleMic } from "./js/views/voicestudio.js";
import { tickOverview } from "./js/views/overview.js";
import "./js/views/settings.js";
import "./js/notify.js";
import "./js/reminders.js";
import { close as closePalette, isOpen as paletteOpen, openPalette } from "./js/palette.js";
import { ORDER, go, start } from "./js/nav.js";

// ---------- actions (quick actions and the command palette) ----------

const ACTIONS = {
  "new-conversation": () => {
    if (newConversation()) go("assistant");
    else toast("Not linked to Vulcan.", "warn");
  },
  voice: () => {
    if (!toggleMic()) {
      go("voice");
      toast("Voice isn't installed (pip install -e .[voice]).", "warn");
    }
  },
  speak: () => {
    if (store.voice.available && store.voice.available.tts) setSpeakOn(!store.voice.speakOn);
    else toast("Voice isn't installed (pip install -e .[voice]).", "warn");
  },
  plan: () => {
    go("workflows");
    startGoal("plan");
  },
  delegate: () => {
    go("workflows");
    startGoal("delegate");
  },
  develop: () => {
    go("workflows");
    startGoal("develop");
  },
  "search-memory": () => {
    go("memory", "long-term");
    searchMemory();
  },
  capabilities: () => go("capabilities", "skills"),
  diagnostics: () => go("monitor", "diagnostics"),
  reflect: () => {
    go("agents", "reflection");
    reflect();
  },
  claude: () => {
    go("assistant");
    $("claude").click();
  },
  screen: () => {
    go("assistant");
    $("screen").click();
  },
  brief: () => {
    if (sendMessage("morning brief")) go("assistant");
    else toast("Not linked to Vulcan.", "warn");
  },
  reminders: () => {
    if (sendMessage("list reminders")) go("assistant");
    else toast("Not linked to Vulcan.", "warn");
  },
  "copy-diagnostics": () => $("copy-diag").click(),
  stop: () => stopAll("palette"),
  "system-check": () => {
    go("monitor", "check");
    $("run-check").click();
  },
  sidebar: () => prefs.set("sidebar", prefs.get("sidebar") === "collapsed" ? "open" : "collapsed"),
};

bus.on("action", (name) => {
  if (name.startsWith("workflow:")) {
    selectWorkflow(name.slice(9));
    go("workflows");
    return;
  }
  if (ACTIONS[name]) ACTIONS[name]();
});

// ---------- keyboard ----------
// Few shortcuts, none that browsers keep for themselves (Ctrl+N opens a window, so new
// conversation is Alt+N).

document.addEventListener("keydown", (e) => {
  const key = e.key.toLowerCase();
  // The stop key, same as the global one (python -m vulcan.stop install).
  if (e.ctrlKey && e.altKey && !e.metaKey && (key === "s" || e.code === "KeyS")) {
    e.preventDefault();
    stopAll("key");
    return;
  }
  if ((e.ctrlKey || e.metaKey) && key === "k") {
    e.preventDefault();
    if (paletteOpen()) closePalette();
    else openPalette();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && key === "/") {
    e.preventDefault();
    go("assistant");
    focusInput();
    return;
  }
  if (e.altKey && !e.ctrlKey && !e.metaKey && key === "n") {
    e.preventDefault();
    ACTIONS["new-conversation"]();
    return;
  }
  if (e.altKey && !e.ctrlKey && !e.metaKey && /^[0-9]$/.test(e.key)) {
    e.preventDefault();
    go(ORDER[e.key === "0" ? 9 : Number(e.key) - 1]);
    return;
  }
  if (e.key === "Escape") {
    if (paletteOpen()) return closePalette();
    bus.emit("escape");
  }
});

// ---------- clock ----------

function tick() {
  $("clock").textContent = clockTime(new Date(), true);
  tickOverview();
}
tick();
setInterval(tick, 1000);

// ---------- top bar link pills ----------

bus.on("link", ({ kind, text }) => {
  const pill = $("pill-bridge");
  pill.dataset.tone = kind === "online" ? "ok" : kind === "connecting" ? "warn" : "bad";
  pill.querySelector("span").textContent = kind === "online" ? "linked" : text.toLowerCase();
  pill.title = `The link between this page and Vulcan: ${text}`;
});
bus.on("msg:status", (m) => {
  const pill = $("pill-model");
  pill.dataset.tone = m.ollama_online ? "ok" : "bad";
  pill.querySelector("span").textContent = m.ollama_online ? m.model : "Ollama offline";
  pill.title = `Ollama ${m.ollama_online ? "online" : "offline"} - model ${m.model}`;
});
bus.on("link", ({ kind }) => {
  if (kind !== "online") {
    $("pill-model").dataset.tone = "off";
    $("pill-model").querySelector("span").textContent = "-";
  }
});

start();
connect();
