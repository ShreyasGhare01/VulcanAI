// The WebSocket to the bridge (protocol: docs/architecture/bridge_protocol.md). Every server
// message is re-emitted on the bus as "msg:<type>"; the modules listen for what they show.

import { api, bus, noteProblem, store } from "./core.js";

const RETRY_MAX_MS = 15000;
// The WebSocket only sends status on connect; /status is polled for changes while linked.
const STATUS_POLL_MS = 15000;

let ws = null;
let retryDelayMs = 1000;
let reconnectTimer = null;
let countdownTimer = null;
let statusTimer = null;
let nextId = 1;

export function newId(prefix = "") {
  return `${prefix}${nextId++}`;
}

export function isOnline() {
  return store.link === "online";
}

// Sends a message; false when not linked (nothing is queued in the browser).
export function send(message) {
  if (!ws || store.link !== "online") return false;
  ws.send(JSON.stringify(message));
  return true;
}

function setLink(kind, text) {
  store.link = kind;
  store.linkText = text;
  bus.emit("link", { kind, text });
}

export function connect() {
  clearTimeout(reconnectTimer);
  clearInterval(countdownTimer);
  setLink("connecting", "CONNECTING");
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws`);
  ws = socket;

  socket.onopen = () => {
    retryDelayMs = 1000;
    setLink("online", "LINKED");
    clearInterval(statusTimer);
    statusTimer = setInterval(pollStatus, STATUS_POLL_MS);
  };

  socket.onmessage = (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (message && typeof message.type === "string") bus.emit(`msg:${message.type}`, message);
  };

  socket.onclose = () => {
    if (ws !== socket) return;
    const wasConnected = store.link === "online";
    clearInterval(statusTimer);
    if (wasConnected) noteProblem("bridge", "The link to Vulcan was lost.");
    const retryAt = performance.now() + retryDelayMs;
    const prefix = wasConnected ? "LINK LOST" : "OFFLINE";
    const countdown = () => {
      const secs = Math.max(0, Math.ceil((retryAt - performance.now()) / 1000));
      setLink("offline", `${prefix} - RETRY ${secs}s`);
    };
    countdown();
    countdownTimer = setInterval(countdown, 1000);
    reconnectTimer = setTimeout(connect, retryDelayMs);
    retryDelayMs = Math.min(retryDelayMs * 2, RETRY_MAX_MS);
    if (!wasConnected) checkSignedIn();
  };
}

// The bridge refuses a browser without its access cookie (e.g. the token file was replaced).
// Retrying can't fix that, so say what will: the link Vulcan prints at startup.
async function checkSignedIn() {
  let response;
  try {
    response = await fetch("/status", { cache: "no-store" });
  } catch {
    return; // the bridge is down: keep retrying
  }
  if (response.status !== 401) return;
  clearTimeout(reconnectTimer);
  clearInterval(countdownTimer);
  setLink("locked", "LOCKED - OPEN THE LINK VULCAN PRINTED");
}

export async function pollStatus() {
  if (store.link !== "online") return;
  try {
    bus.emit("msg:status", { type: "status", ...(await api("/status")) });
  } catch {
    // The link's own close handler reports the outage.
  }
}

bus.on("msg:status", (m) => {
  const before = store.status;
  store.status = m;
  if (before && before.ollama_online && !m.ollama_online) noteProblem("ollama", "Ollama went offline.");
});
bus.on("msg:toolbox", (m) => {
  store.skills = m.skills || [];
  store.autoTools = m.auto_tools === true;
  store.summaryWhenIdle = m.summary_when_idle !== false;
  setTimeout(pollStatus, 500); // a switch flipped: show its Life Log entry
});
bus.on("msg:workflows", (m) => {
  store.workflows = m.workflows || [];
});
bus.on("msg:reflection", () => setTimeout(pollStatus, 500));
