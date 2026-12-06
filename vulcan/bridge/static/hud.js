// Vulcan HUD: talks to the bridge over /ws (protocol: docs/architecture/bridge_protocol.md).
"use strict";

const $ = (id) => document.getElementById(id);

const ui = {
  body: document.body,
  log: $("log"),
  input: $("input"),
  send: $("send"),
  composer: $("composer"),
  linkText: $("link-text"),
  coreLabel: $("core-label"),
  core: $("core"),
};

const state = {
  ws: null,
  connected: false,
  retryDelayMs: 1000,
  reconnectTimer: null,
  countdownTimer: null,
  nextId: 1,
  waiting: [], // ids sent but not started yet, in order
  replies: new Map(), // id -> { line, body, sentAt, startedAt, firstTokenAt, chunks, text }
  current: null, // id of the reply being worked on
  thinkTimer: null,
};

const RETRY_MAX_MS = 15000;

// ---------- transcript ----------

function nearBottom() {
  const { scrollTop, scrollHeight, clientHeight } = ui.log;
  return scrollHeight - scrollTop - clientHeight < 80;
}

function scrollIfFollowing(wasNearBottom) {
  if (wasNearBottom) ui.log.scrollTop = ui.log.scrollHeight;
}

function addLine(kind, who, text, after = null) {
  const follow = nearBottom();
  const line = document.createElement("article");
  line.className = `msg msg-${kind}`;
  const label = document.createElement("header");
  label.className = "who";
  label.textContent = who;
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;
  const meta = document.createElement("footer");
  meta.className = "meta";
  line.append(label, body, meta);
  if (after) after.after(line);
  else ui.log.append(line);
  scrollIfFollowing(follow);
  return line;
}

function setMeta(line, text) {
  line.querySelector(".meta").textContent = text;
}

// ---------- HUD state ----------

// offline | standby | queued | forging | speaking
function setMode(mode, label) {
  ui.body.className = `state-${mode}`;
  ui.coreLabel.textContent = label || mode.toUpperCase();
}

function refreshMode() {
  if (!state.connected) return setMode("offline", "OFFLINE");
  if (state.current !== null) {
    const r = state.replies.get(state.current);
    if (r && r.firstTokenAt === undefined) return; // the thinking timer owns the label
    return setMode("speaking", "SPEAKING");
  }
  if (state.waiting.length) return setMode("queued", "QUEUED");
  setMode("standby", "STANDBY");
}

function startThinking(id) {
  stopThinking();
  const r = state.replies.get(id);
  const tick = () => {
    const secs = ((performance.now() - r.startedAt) / 1000).toFixed(1);
    setMode("forging", `FORGING ${secs}s`);
    r.body.dataset.thinking = `forging a reply... ${secs}s`;
  };
  tick();
  state.thinkTimer = setInterval(tick, 100);
}

function stopThinking() {
  if (state.thinkTimer) clearInterval(state.thinkTimer);
  state.thinkTimer = null;
}

function setLink(kind, text) {
  ui.linkText.textContent = text;
  document.getElementById("link").dataset.state = kind;
  ui.send.disabled = kind !== "online";
}

// ---------- connection ----------

function connect() {
  clearTimeout(state.reconnectTimer);
  clearInterval(state.countdownTimer);
  setLink("connecting", "CONNECTING");
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${scheme}://${location.host}/ws`);
  state.ws = ws;

  ws.onopen = () => {
    state.connected = true;
    state.retryDelayMs = 1000;
    setLink("online", "LINKED");
    refreshMode();
  };

  ws.onmessage = (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    handle(message);
  };

  ws.onclose = () => {
    if (state.ws !== ws) return;
    const wasConnected = state.connected;
    state.connected = false;
    interruptInFlight();
    refreshMode();
    // Count down to the next attempt so the user can see the HUD is still trying.
    const retryAt = performance.now() + state.retryDelayMs;
    const prefix = wasConnected ? "LINK LOST" : "OFFLINE";
    const countdown = () => {
      const secs = Math.max(0, Math.ceil((retryAt - performance.now()) / 1000));
      setLink("offline", `${prefix} - RETRY ${secs}s`);
    };
    countdown();
    clearInterval(state.countdownTimer);
    state.countdownTimer = setInterval(countdown, 250);
    state.reconnectTimer = setTimeout(connect, state.retryDelayMs);
    state.retryDelayMs = Math.min(state.retryDelayMs * 2, RETRY_MAX_MS);
  };
}

// Replies in progress are lost when the link drops. The bridge still finishes them (and their
// memory work), but there is nowhere to send them.
function interruptInFlight() {
  stopThinking();
  for (const id of [state.current, ...state.waiting]) {
    if (id === null) continue;
    const r = state.replies.get(id);
    if (!r) continue;
    const line = r.line || r.userLine;
    if (r.line) delete r.body.dataset.thinking;
    line.classList.add("interrupted");
    setMeta(line, "link lost - reply interrupted");
  }
  state.current = null;
  state.waiting = [];
}

// ---------- protocol ----------

function handle(m) {
  const r = state.replies.get(m.id);
  switch (m.type) {
    case "status":
      onStatus(m);
      break;
    case "reply_start": {
      if (!r) return;
      state.waiting = state.waiting.filter((id) => id !== m.id);
      state.current = m.id;
      r.startedAt = performance.now();
      setMeta(r.userLine, "");
      // Directly under its own question, even if later questions were sent meanwhile.
      r.line = addLine("vulcan", "VULCAN", "", r.userLine);
      r.body = r.line.querySelector(".body");
      startThinking(m.id);
      break;
    }
    case "token": {
      if (!r || !r.body) return;
      if (r.firstTokenAt === undefined) {
        r.firstTokenAt = performance.now();
        stopThinking();
        delete r.body.dataset.thinking;
        refreshMode();
      }
      const follow = nearBottom();
      r.chunks += 1;
      r.text += m.text;
      r.body.textContent = r.text;
      scrollIfFollowing(follow);
      onToken(r);
      break;
    }
    case "reply_end": {
      if (!r) return;
      stopThinking();
      if (r.body) delete r.body.dataset.thinking;
      const t = m.metrics || {};
      const ttft = t.time_to_first_token_ms;
      setMeta(r.line, `first token ${fmtMs(ttft)} / total ${fmtMs(t.total_ms)}`);
      state.current = null;
      onReplyEnd(r, m);
      refreshMode();
      break;
    }
    case "error": {
      stopThinking();
      const line = r && r.line ? r.line : addLine("error", "ERROR", "");
      if (r && r.body) delete r.body.dataset.thinking;
      line.classList.add("failed");
      setMeta(line, `error: ${m.message}`);
      if (r) {
        state.waiting = state.waiting.filter((id) => id !== m.id);
        if (state.current === m.id) state.current = null;
      }
      refreshMode();
      break;
    }
  }
}

function fmtMs(ms) {
  if (ms === null || ms === undefined) return "-";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

// Hooks filled in by later sections.
function onStatus(_m) {}
// Each token makes the forge core flare once (restart the CSS animation).
function onToken(_r) {
  ui.core.classList.remove("tick");
  void ui.core.getBoundingClientRect();
  ui.core.classList.add("tick");
}
function onReplyEnd(_r, _m) {}

// ---------- sending ----------

function sendMessage(text) {
  if (!state.connected || !text.trim()) return false;
  const id = String(state.nextId++);
  const userLine = addLine("user", "YOU", text);
  state.replies.set(id, { userLine, sentAt: performance.now(), chunks: 0, text: "" });
  state.waiting.push(id);
  state.ws.send(JSON.stringify({ type: "user_message", id, text }));
  if (state.current !== null) setMeta(userLine, "queued");
  refreshMode();
  return true;
}

function autoGrow() {
  ui.input.style.height = "auto";
  ui.input.style.height = `${Math.min(ui.input.scrollHeight, 160)}px`;
}

ui.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  if (sendMessage(ui.input.value)) {
    ui.input.value = "";
    autoGrow();
  }
});

ui.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    ui.composer.requestSubmit();
  }
});
ui.input.addEventListener("input", autoGrow);

connect();
