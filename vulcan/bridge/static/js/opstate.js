// Vulcan's operating state, worked out from real events only: the link, the status Ollama
// reports, the reply queue, approvals, workflows and the local voice. It drives the AI core,
// the State pill and the Overview's headline. Nothing here is animated for show: if Vulcan is
// idle, the core is idle.

import { $, bus, store } from "./core.js";

// state -> [label, headline, detail, pill tone]
const STATES = {
  offline: ["OFFLINE", "Offline", "No link to Vulcan. Retrying.", "off"],
  locked: ["LOCKED", "Locked", "Open the link Vulcan printed when it started to sign this browser in.", "bad"],
  connecting: ["CONNECTING", "Connecting", "Opening the link to Vulcan.", "warn"],
  "model-offline": ["MODEL OFFLINE", "Model offline", "Ollama isn't answering. Start it with \"ollama serve\".", "bad"],
  error: ["ERROR", "Last reply failed", "", "bad"],
  approval: ["AWAITING APPROVAL", "Waiting for your approval", "", "warn"],
  transcribing: ["TRANSCRIBING", "Transcribing", "Turning your speech into text on this computer.", "hot"],
  hearing: ["HEARING YOU", "Hearing you", "Speech detected on the mic.", "hot"],
  tool: ["RUNNING TOOL", "Running a tool", "", "hot"],
  processing: ["FORGING", "Processing", "The model is working on its first words.", "hot"],
  responding: ["RESPONDING", "Responding", "The reply is streaming in.", "hot"],
  speaking: ["SPEAKING", "Speaking", "Reading the reply aloud with the local voice.", "hot"],
  listening: ["LISTENING", "Listening", "The mic is open.", "ok"],
  waiting: ["WAKE WORD", "Waiting for the wake word", "", "ok"],
  workflow: ["WORKFLOW", "Running a workflow", "", "hot"],
  review: ["NEEDS YOU", "A workflow is waiting for you", "", "warn"],
  queued: ["QUEUED", "Queued", "Messages are waiting their turn.", "warn"],
  standby: ["STANDBY", "Standby", "Ready for your next request.", "ok"],
};

// A failed reply shows as an error for this long, unless something newer happens.
const ERROR_SHOW_MS = 20000;
// A tool whose "done" never arrived (a dropped link) stops counting as running after this.
const TOOL_STALE_MS = 10 * 60 * 1000;
// capability -> when it started, from the bridge's tool_activity messages.
const runningTools = new Map();
let forgingSecs = 0;
let current = null;

function compute() {
  if (store.link === "locked") return "locked";
  if (store.link === "connecting") return "connecting";
  if (store.link !== "online") return "offline";
  if (store.approvals.length) return "approval";
  const chat = store.chat;
  const v = store.voice;
  if (v.listen === "transcribing") return "transcribing";
  if (v.listen === "hearing") return "hearing";
  for (const [name, at] of runningTools) if (Date.now() - at > TOOL_STALE_MS) runningTools.delete(name);
  if (runningTools.size) return "tool";
  if (chat.current !== null) {
    const r = chat.replies.get(chat.current);
    return r && r.firstTokenAt === undefined ? "processing" : "responding";
  }
  if (v.speaking) return "speaking";
  if (store.status && store.status.ollama_online === false) return "model-offline";
  if (store.lastError && Date.now() - store.lastError.at < ERROR_SHOW_MS) return "error";
  if (chat.waiting.length) return "queued";
  if (store.workflows.some((w) => w.status === "running")) return "workflow";
  if (store.workflows.some((w) => w.status === "review" || w.status === "failed")) return "review";
  if (v.listen === "listening") return "listening";
  if (v.listen === "waiting") return "waiting";
  return "standby";
}

function detailFor(state) {
  switch (state) {
    case "error":
      return store.lastError ? store.lastError.message : "";
    case "approval": {
      const n = store.approvals.length;
      return `${store.approvals[0].capability}${n > 1 ? ` and ${n - 1} more` : ""} needs a yes or no.`;
    }
    case "workflow": {
      const wf = store.workflows.find((w) => w.status === "running");
      const step = wf && wf.steps.find((s) => s.status === "running");
      return wf ? `${wf.goal}${step ? ` - step: ${step.title}` : ""}` : "";
    }
    case "review": {
      const wf = store.workflows.find((w) => w.status === "review" || w.status === "failed");
      return `${wf.status === "review" ? "Review what an agent wrote" : "A step failed (retry, skip or abort)"}: ${wf.goal}`;
    }
    case "tool": {
      const names = [...runningTools.keys()];
      const secs = (Date.now() - Math.min(...runningTools.values())) / 1000;
      return `${names.join(", ")} (${secs.toFixed(0)}s)`;
    }
    case "processing":
      return `The model is working on its first words (${forgingSecs.toFixed(1)}s).`;
    case "queued":
      return `${store.chat.waiting.length} message${store.chat.waiting.length === 1 ? "" : "s"} waiting their turn.`;
    case "waiting":
      return `Say "${store.voice.wakePhrase || "Vulcan"}" to talk.`;
    default:
      return STATES[state][2];
  }
}

export function refresh() {
  const state = compute();
  const [label, headline, , tone] = STATES[state];
  const shownLabel = state === "processing" ? `FORGING ${forgingSecs.toFixed(1)}s` : label;
  if (document.body.dataset.op !== state) document.body.dataset.op = state;
  $("core-label").textContent = shownLabel;
  $("hero-state").textContent = headline;
  $("hero-detail").textContent = detailFor(state);
  const pill = $("pill-state");
  pill.dataset.tone = tone;
  pill.querySelector("span").textContent = label;
  if (state !== current) {
    current = state;
    bus.emit("opstate", { state, label: shownLabel });
  } else if (state === "processing") {
    $("chat-state").textContent = shownLabel;
  }
}

export function currentState() {
  return current;
}

for (const event of ["link", "approvals", "chat", "workflows-changed", "voice", "msg:status", "msg:workflows"]) {
  bus.on(event, refresh);
}
bus.on("msg:tool_activity", (m) => {
  if (m.state === "running") runningTools.set(m.capability, Date.now());
  else runningTools.delete(m.capability);
  refresh();
});
bus.on("link", () => {
  if (store.link !== "online") runningTools.clear();
});
// Keep the running tool's seconds counting.
setInterval(() => {
  if (current === "tool") refresh();
}, 1000);
bus.on("forging", (secs) => {
  forgingSecs = secs;
  refresh();
});
// An error fades back to the real state on its own.
setInterval(() => {
  if (current === "error") refresh();
}, 2000);

// Each token makes the core flare once (restart the CSS animation).
const core = $("core");
bus.on("token", () => {
  core.classList.remove("tick");
  void core.getBoundingClientRect();
  core.classList.add("tick");
});
