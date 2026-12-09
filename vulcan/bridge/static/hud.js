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
  mic: $("mic"),
  speak: $("speak"),
  claude: $("claude"),
  screen: $("screen"),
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
  skills: [], // the toolbox as the server last sent it
  autoTools: false, // "Let Vulcan pick tools", as the server last sent it
  workflows: [], // as the server last sent them, newest first
  wfOpen: new Map(), // details key -> open?, so a redraw keeps what the user expanded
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
  updateTelemetry();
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
  ui.claude.disabled = kind !== "online";
  ui.screen.disabled = kind !== "online";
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
    startStatusPolling();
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
    clearInterval(statusTimer);
    interruptInFlight();
    showToolbox(state.skills); // switches only work while linked
    showWorkflows(state.workflows);
    refreshMode();
    if (!wasConnected) checkSignedIn();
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
  clearTimeout(state.reconnectTimer);
  clearInterval(state.countdownTimer);
  setLink("offline", "LOCKED - OPEN THE LINK VULCAN PRINTED");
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
    case "history":
      showHistory(m.turns || []);
      break;
    case "toolbox":
      showToolbox(m.skills || [], m.auto_tools === true);
      setTimeout(pollStatus, 500); // a switch flipped: show its Life Log entry
      break;
    case "workflows":
      showWorkflows(m.workflows || []);
      break;
    case "claude_handoff":
      showHandoff(m);
      break;
    case "reflection":
      showReflection(m);
      setTimeout(pollStatus, 500); // show its Life Log entry
      break;
    case "approval_request":
      queueApproval(m);
      break;
    case "approval_resolved":
      approvalResolved(m);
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
      updateTelemetry();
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
      // A refused toggle: redraw so its switch works again.
      if (String(m.id).startsWith("skill-")) showToolbox(state.skills);
      if (String(m.id).startsWith("refl-")) $("reflect").disabled = !state.connected;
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

// --- reflection (Phase 8) ---
let reflSeq = 0;

function sendReflection(payload) {
  if (!state.connected) return;
  $("reflect").disabled = true; // until the report comes back
  state.ws.send(JSON.stringify({ id: `refl-${++reflSeq}`, ...payload }));
}

function reflButton(label, title, payload) {
  const b = el("button", "switch", label);
  b.type = "button";
  b.title = title;
  b.disabled = !state.connected;
  b.addEventListener("click", () => {
    b.disabled = true;
    sendReflection({ type: "reflection_action", ...payload });
  });
  return b;
}

function count(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function showReflection(m) {
  $("reflect").disabled = !state.connected;
  const box = $("reflection");
  box.replaceChildren();
  const seen = m.looked_at || {};
  box.append(el("p", "wf-meta",
    `${new Date(m.generated_at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}: looked at ${count(seen.life_log, "Life Log entry", "Life Log entries")}, ` +
    `${count(seen.workflows, "workflow", "workflows")} and ${count(seen.memories, "memory", "memories")}.`));

  box.append(el("h3", "refl-head", "What stands out"));
  const findings = el("ul", "refl-list");
  for (const f of m.findings || []) findings.append(el("li", `refl-finding kind-${f.kind}`, f.text));
  if (!findings.children.length) findings.append(el("li", "wf-empty", "Nothing repeats often enough to matter."));
  box.append(findings);

  box.append(el("h3", "refl-head", "Suggested changes"));
  const proposals = el("ul", "refl-list");
  for (const p of m.proposals || []) {
    const li = el("li", "refl-proposal");
    li.append(el("div", "refl-title", p.title));
    if (p.note) li.append(el("div", "refl-note", p.note));
    if (p.archive && p.archive.length) {
      li.append(el("div", "wf-meta", `Keeps: ${p.keep.title}. Archives: ${p.archive.map((a) => a.title).join("; ")}`));
    }
    li.append(el("div", "wf-meta", p.why));
    const controls = el("div", "wf-controls");
    controls.append(
      reflButton("APPLY", "Make this change", { action: "apply", proposal_id: p.id }),
      reflButton("DISMISS", "Don't suggest this again", { action: "dismiss", proposal_id: p.id }),
    );
    li.append(controls);
    proposals.append(li);
  }
  if (!proposals.children.length) proposals.append(el("li", "wf-empty", "None."));
  box.append(proposals);

  const notes = Object.entries(m.notes || {});
  if (notes.length) {
    box.append(el("h3", "refl-head", "Lessons agents are given"));
    const list = el("ul", "refl-list");
    for (const [persona, items] of notes) {
      for (const note of items) {
        const li = el("li", "refl-proposal");
        li.append(el("div", "refl-note", `${persona}: ${note}`));
        const controls = el("div", "wf-controls");
        controls.append(reflButton("REMOVE", "Stop giving the agent this lesson", { action: "remove_note", persona, note }));
        li.append(controls);
        list.append(li);
      }
    }
    box.append(list);
  }
}

$("reflect").addEventListener("click", () => sendReflection({ type: "reflect" }));

// Saved exchanges from before a reload or restart. Only shown on a fresh page: after a
// reconnect, the log already holds them.
function showHistory(turns) {
  if (ui.log.childElementCount) return;
  for (const t of turns) {
    addLine("user", "YOU", t.user).classList.add("history");
    const reply = addLine("vulcan", "VULCAN", t.assistant);
    reply.classList.add("history");
    setMeta(reply, new Date(t.timestamp * 1000).toLocaleString());
    lastQuestion = t.user;
  }
  ui.log.scrollTop = ui.log.scrollHeight;
}

function fmtMs(ms) {
  if (ms === null || ms === undefined) return "-";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

// ---------- toolbox ----------
// Skills and their declared permissions. The server enforces them; this only shows them and
// sends the user's on/off choice.

let toggleSeq = 0;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function showToolbox(skills, autoTools = state.autoTools) {
  state.skills = skills;
  state.autoTools = autoTools;
  const auto = $("auto-tools");
  auto.textContent = autoTools ? "ON" : "OFF";
  auto.setAttribute("aria-pressed", String(autoTools));
  auto.title = autoTools
    ? "On: Vulcan runs the read-only tools it picks without asking"
    : "Off: Vulcan asks before running any tool it picks";
  auto.disabled = !state.connected;
  const list = $("skills");
  list.replaceChildren();
  if (!skills.length) {
    list.append(el("li", "skills-empty", state.connected ? "no skills found" : "-"));
    return;
  }
  for (const s of skills) {
    const item = el("li", `skill${s.enabled ? " on" : ""}`);
    const head = el("div", "skill-head");
    const toggle = el("button", "switch", s.enabled ? "ON" : "OFF");
    toggle.type = "button";
    toggle.setAttribute("aria-pressed", String(s.enabled));
    toggle.setAttribute("aria-label", `${s.name} skill`);
    toggle.title = s.enabled ? `Disable ${s.name}` : `Enable ${s.name}`;
    toggle.disabled = !state.connected;
    toggle.addEventListener("click", () => {
      if (!state.connected) return;
      toggle.disabled = true; // until the server confirms with a new toolbox
      const id = `skill-${++toggleSeq}`;
      state.ws.send(JSON.stringify({ type: "skill_toggle", id, skill: s.name, enabled: !s.enabled }));
    });
    head.append(el("span", "skill-name", s.name), toggle);
    const perms = el("ul", "perms");
    for (const p of s.permissions || []) {
      const chip = el("li", `perm${p.consequential ? " consequential" : ""}`, p.name);
      chip.title = p.consequential
        ? "Consequential: asks for your approval each time it runs"
        : "Read-only";
      perms.append(chip);
    }
    item.append(head, el("p", "skill-desc", s.description || ""), perms);
    list.append(item);
  }
}

$("auto-tools").addEventListener("click", () => {
  if (!state.connected) return;
  $("auto-tools").disabled = true; // until the server confirms with a new toolbox
  const id = `skill-auto-${++toggleSeq}`;
  state.ws.send(JSON.stringify({ type: "auto_tools", id, enabled: !state.autoTools }));
});

// ---------- workflows ----------
// The planner monitor: each workflow's steps, their status, what they depend on and their
// output, with the controls the server accepts. The server runs everything; this only shows
// it and sends the user's choices.

const WF_STATUS = {
  running: "RUNNING",
  paused: "PAUSED",
  failed: "NEEDS YOU",
  review: "REVIEW",
  done: "DONE",
  aborted: "ABORTED",
};
let wfSeq = 0;

function wfAction(workflowId, action, stepId = null, text = null) {
  if (!state.connected) return;
  state.ws.send(JSON.stringify({
    type: "workflow_action", id: `wf-${++wfSeq}`, workflow_id: workflowId, action, step_id: stepId, text,
  }));
}

// What the user has typed into a review box, kept across redraws until they answer.
const wfDrafts = new Map();

function wfButton(label, title, onClick) {
  const b = el("button", "switch", label);
  b.type = "button";
  b.title = title;
  b.disabled = !state.connected;
  b.addEventListener("click", () => {
    b.disabled = true; // until the server sends the updated workflow
    onClick();
  });
  return b;
}

// A <details> whose open state survives redraws (defaulting to `open` the first time).
function wfDetails(key, open, className = "") {
  const d = el("details", className);
  d.open = state.wfOpen.has(key) ? state.wfOpen.get(key) : open;
  d.addEventListener("toggle", () => state.wfOpen.set(key, d.open));
  return d;
}

function showWorkflows(workflows) {
  state.workflows = workflows;
  const list = $("workflows");
  if (!workflows.length) {
    list.replaceChildren(el("li", "wf-empty", state.connected ? "None yet" : "-"));
    return;
  }
  list.replaceChildren(...workflows.map((wf, i) => {
    const item = el("li", `wf status-${wf.status}`);
    const finished = wf.status === "done" || wf.status === "aborted";
    const box = wfDetails(`wf:${wf.id}`, i === 0 || !finished);
    const summary = el("summary");
    summary.append(el("span", "wf-badge", WF_STATUS[wf.status] || wf.status), el("span", "wf-goal", wf.goal));
    summary.title = wf.goal;
    box.append(summary);

    const controls = el("div", "wf-controls");
    if (wf.status === "running") controls.append(wfButton("PAUSE", "Pause after the step that's running", () => wfAction(wf.id, "pause")));
    if (wf.status === "paused") controls.append(wfButton("RESUME", "Carry on from the next step", () => wfAction(wf.id, "resume")));
    if (!finished) controls.append(wfButton("ABORT", "Stop this workflow for good", () => wfAction(wf.id, "abort")));
    if (controls.childElementCount) box.append(controls);

    const number = new Map(wf.steps.map((s, n) => [s.step_id, n + 1]));
    const steps = el("ol", "wf-steps");
    for (const s of wf.steps) {
      const step = el("li", `wf-step status-${s.status}`);
      const head = el("div", "wf-step-head");
      head.append(el("span", "wf-dot"), el("span", "wf-title", `${number.get(s.step_id)}. ${s.title}`));
      head.title = `${s.status}${s.attempts > 1 ? ` (${s.attempts} tries)` : ""}`;
      const after = s.depends_on.map((d) => number.get(d)).filter(Boolean);
      const what = s.capability === "agent.ask" ? "writes" : s.capability;
      if (s.agent) head.prepend(el("span", "wf-agent", s.agent));
      step.append(head, el("p", "wf-meta", what + (after.length ? ` - after ${after.join(", ")}` : "")));
      if (s.status === "review" && s.capability === "claude.handoff") {
        // Vulcan never calls Claude: the user copies the prompt into claude.ai and pastes the
        // answer back here.
        const key = `${wf.id}:${s.step_id}`;
        const prompt = wfDetails(`prompt:${key}`, false, "wf-output");
        prompt.append(el("summary", "", "prompt for Claude"), el("pre", "", s.output || ""));
        const box = el("textarea", "wf-review");
        box.value = wfDrafts.get(key) || "";
        box.rows = 6;
        box.placeholder = "Paste Claude's answer here (empty or LGTM: nothing to change)";
        box.setAttribute("aria-label", "Claude's answer");
        box.addEventListener("input", () => wfDrafts.set(key, box.value));
        const decide = el("div", "wf-controls");
        decide.append(
          wfButton("COPY & OPEN CLAUDE", "Copy the prompt and open claude.ai to paste it", () => {
            copyText(s.output || "").catch(() => {});
            window.open(CLAUDE_URL, "_blank", "noopener");
          }),
          wfButton("USE ANSWER", "Go on with Claude's answer (its fixes are written and checked)", () => {
            wfDrafts.delete(key);
            wfAction(wf.id, "approve", s.step_id, box.value);
          }),
          wfButton("REJECT", "Stop here; then Retry or Skip", () => {
            wfDrafts.delete(key);
            wfAction(wf.id, "reject", s.step_id);
          }),
        );
        step.append(el("p", "wf-hint", "Claude's turn: copy the prompt into Claude, then paste its answer:"), prompt, box, decide);
      } else if (s.status === "review") {
        // The human-in-the-loop gate: nothing an agent writes is used until approved here.
        const key = `${wf.id}:${s.step_id}`;
        const box = el("textarea", "wf-review");
        box.value = wfDrafts.has(key) ? wfDrafts.get(key) : s.output || "";
        box.rows = 6;
        box.setAttribute("aria-label", `What the ${s.agent} agent wrote; edit it before approving if you like`);
        box.addEventListener("input", () => wfDrafts.set(key, box.value));
        const decide = el("div", "wf-controls");
        decide.append(
          wfButton("APPROVE", "Use this (with your edits) in the next steps", () => {
            wfDrafts.delete(key);
            wfAction(wf.id, "approve", s.step_id, box.value);
          }),
          wfButton("REJECT", "Don't use it; then Retry or Skip", () => {
            wfDrafts.delete(key);
            wfAction(wf.id, "reject", s.step_id);
          }),
        );
        step.append(el("p", "wf-hint", `Review what the ${s.agent} agent wrote:`), box, decide);
      }
      if (s.status === "failed") {
        step.append(el("p", "wf-error", s.error || "Failed."));
        if (s.hint) step.append(el("p", "wf-hint", s.hint));
        const fix = el("div", "wf-controls");
        fix.append(
          wfButton("RETRY", "Run this step again", () => wfAction(wf.id, "retry", s.step_id)),
          wfButton("SKIP", "Skip it; later steps get an empty result", () => wfAction(wf.id, "skip", s.step_id)),
        );
        // Offered where Claude can help: a step that tried self-repair, or one after Claude's turn.
        const handoff = wf.steps.findIndex((x) => x.capability === "claude.handoff");
        if (handoff >= 0 && (s.repair_to || wf.steps.indexOf(s) > handoff)) {
          fix.prepend(wfButton("ASK CLAUDE", "Hand it to Claude: Vulcan prepares a prompt for you to paste", () => wfAction(wf.id, "claude", s.step_id)));
        }
        step.append(fix);
      }
      if (s.output && s.status !== "review") {
        const out = wfDetails(`out:${wf.id}:${s.step_id}`, false, "wf-output");
        out.append(el("summary", "", "output"), el("pre", "", s.output));
        step.append(out);
      }
      steps.append(step);
    }
    box.append(steps);
    item.append(box);
    return item;
  }));
}

// ---------- telemetry ----------

const STATUS_POLL_MS = 15000;
const startedAt = Date.now();
let sentCount = 0;
let statusTimer = null;

function setT(id, text, tone = "") {
  const el = $(id);
  el.textContent = text;
  el.title = text;
  el.className = tone;
}

function onStatus(m) {
  setT("t-ollama", m.ollama_online ? "online" : "offline", m.ollama_online ? "" : "bad");
  setT("t-model", m.model || "-");
  const pending = m.pending_memory;
  setT("t-pending", pending === undefined ? "-" : String(pending), pending > 0 ? "hot" : "");
  setT("t-memories", m.memories === undefined ? "-" : String(m.memories));
  setT("t-turns", m.saved_turns === undefined ? "-" : String(m.saved_turns));
  setT("t-db", m.db_bytes === undefined ? "-" : fmtBytes(m.db_bytes));
  // null: Chroma isn't available (memory search falls back to SQLite) or the vault is off.
  setT("t-vectors", m.memory_vectors == null ? "off" : String(m.memory_vectors), m.memory_vectors == null ? "bad" : "");
  setT("t-vault", m.vault_chunks == null ? "off" : String(m.vault_chunks));
  setT(
    "t-summary",
    m.summary_updated == null
      ? "none yet"
      : new Date(m.summary_updated * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }),
  );
  showLifeLog(m.life_log);
}

function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// Latest Life Log entries, newest first: what Vulcan ran, refused or remembered.
function showLifeLog(entries) {
  if (!Array.isArray(entries)) return;
  const list = $("lifelog");
  if (!entries.length) {
    list.replaceChildren(Object.assign(document.createElement("li"), { className: "lifelog-empty", textContent: "Nothing yet" }));
    return;
  }
  list.replaceChildren(
    ...entries.map((e) => {
      const li = document.createElement("li");
      li.className = `lifelog-entry ${e.result === "ok" ? "ok" : "not-ok"}`;
      const when = document.createElement("time");
      const d = new Date(e.timestamp * 1000);
      when.textContent = clockTime(d, false);
      when.dateTime = d.toISOString();
      when.title = d.toLocaleString();
      const what = document.createElement("span");
      what.textContent = e.action;
      what.title = `${e.action} (${e.result})`;
      li.append(when, what);
      return li;
    }),
  );
}

// The WebSocket only sends status on connect; poll /status for changes while linked.
async function pollStatus() {
  if (!state.connected) return;
  try {
    const res = await fetch("/status", { cache: "no-store" });
    if (res.ok) onStatus(await res.json());
  } catch {
    // The link's own close handler reports the outage.
  }
}

function startStatusPolling() {
  clearInterval(statusTimer);
  statusTimer = setInterval(pollStatus, STATUS_POLL_MS);
}

function updateTelemetry() {
  setT("t-link", state.connected ? "linked" : "offline", state.connected ? "" : "bad");
  setT("t-waiting", String(state.waiting.length), state.waiting.length ? "hot" : "");
  setT("t-messages", String(sentCount));
}

function pad(n) {
  return String(n).padStart(2, "0");
}

// 12-hour time with AM/PM, e.g. "9:05:07 PM" (or "9:05 PM" without seconds).
function clockTime(d, withSeconds) {
  const h = d.getHours() % 12 || 12;
  const s = withSeconds ? `:${pad(d.getSeconds())}` : "";
  return `${h}:${pad(d.getMinutes())}${s} ${d.getHours() < 12 ? "AM" : "PM"}`;
}

function tickClock() {
  const now = new Date();
  $("clock").textContent = clockTime(now, true);
  const up = Math.floor((Date.now() - startedAt) / 1000);
  const h = Math.floor(up / 3600);
  const mmss = `${pad(Math.floor(up / 60) % 60)}:${pad(up % 60)}`;
  $("t-uptime").textContent = h ? `${h}:${mmss}` : mmss;
}
// Each token makes the forge core flare once (restart the CSS animation).
function onToken(r) {
  speakFeed(r);
  ui.core.classList.remove("tick");
  void ui.core.getBoundingClientRect();
  ui.core.classList.add("tick");
}
function onReplyEnd(r, m) {
  const t = m.metrics || {};
  setT("t-ttft", fmtMs(t.time_to_first_token_ms));
  setT("t-total", fmtMs(t.total_ms));
  setT("t-chunks", String(r.chunks));
  const hits = t.memory_hits;
  setT("t-recall", hits === undefined || hits === null ? "-" : String(hits), hits > 0 ? "hot" : "");
  const notes = t.vault_notes;
  setT("t-vault", notes === undefined || notes === null ? "-" : String(notes), notes > 0 ? "hot" : "");
  speakRest(r);
  // Memory extraction for this reply has just been queued.
  setTimeout(pollStatus, 1500);
}

// ---------- sending ----------

function sendMessage(text) {
  if (!state.connected || !text.trim()) return false;
  const id = String(state.nextId++);
  stopSpeaking();
  const userLine = addLine("user", "YOU", text);
  sentCount += 1;
  state.replies.set(id, { userLine, sentAt: performance.now(), chunks: 0, text: "" });
  // Anything already ahead in line means this one waits its turn.
  if (state.current !== null || state.waiting.length) setMeta(userLine, "queued");
  state.waiting.push(id);
  state.ws.send(JSON.stringify({ type: "user_message", id, text }));
  lastQuestion = text;
  refreshMode();
  return true;
}

// ---------- send to Claude ----------
// Vulcan can't call Claude on the user's plan, so it prepares the prompt and the user pastes it
// into claude.ai themselves. Nothing leaves this machine until they do.

let lastQuestion = "";
const CLAUDE_URL = "https://claude.ai/new";
// claude.ai fills its message box from ?q= (it cuts the text at about 14,000 characters), so
// longer prompts are only copied.
const PREFILL_MAX = 12000;
const PICK_UP = "Please pick up this conversation and help me with my last question.";

function requestHandoff() {
  const typed = ui.input.value.trim();
  // With an empty box the chat itself is the question.
  const text = typed || (lastQuestion ? PICK_UP : "");
  if (!state.connected || !text) {
    ui.input.focus();
    return;
  }
  state.ws.send(
    JSON.stringify({ type: "claude_handoff", id: `h${state.nextId++}`, text, include_chat: true }),
  );
  if (typed) {
    ui.input.value = "";
    autoGrow();
  }
}

function showHandoff(m) {
  const line = addLine("claude", "FOR CLAUDE", m.prompt);
  const parts = [];
  if (m.chat_turns) parts.push(`the last ${m.chat_turns} exchange${m.chat_turns === 1 ? "" : "s"}`);
  if (m.memories) parts.push(`${m.memories} memor${m.memories === 1 ? "y" : "ies"}`);
  if (m.vault_notes) parts.push(`${m.vault_notes} vault note${m.vault_notes === 1 ? "" : "s"}`);
  const added = parts.length ? `adds ${parts.join(", ")}` : "no extra context found";
  setMeta(line, `${added} - nothing is sent until you send it in Claude`);
  const prefill = m.prompt.length <= PREFILL_MAX;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "handoff";
  button.textContent = "Send to Claude";
  button.title = prefill
    ? "Open claude.ai with this prompt filled in (it's copied too). You press send there."
    : "Copy this prompt and open claude.ai to paste it";
  button.addEventListener("click", () => {
    // Copy first, while this page still has focus; then open Claude in a new tab.
    const opened = "opened in Claude with the prompt filled in - check it and press send there";
    copyText(m.prompt).then(
      () => setMeta(line, prefill ? `${opened} (also copied)` : "copied - paste it into Claude"),
      () => setMeta(line, prefill ? opened : "couldn't copy automatically - select the text above and copy it"),
    );
    const url = prefill ? `${CLAUDE_URL}?q=${encodeURIComponent(m.prompt)}` : CLAUDE_URL;
    window.open(url, "_blank", "noopener");
  });
  line.append(button);
}

// The older copy command works inside the click without asking for clipboard permission;
// the Clipboard API is the fallback.
function copyText(text) {
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.append(area);
  area.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  }
  area.remove();
  ui.input.focus();
  if (copied) return Promise.resolve();
  return navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject();
}

ui.claude.addEventListener("click", requestHandoff);

// ---------- read the screen ----------
// Sends "read my screen" (with the typed text as the question). The server asks for approval,
// then waits a few seconds so the user can bring the window to read to the front.

ui.screen.addEventListener("click", () => {
  const question = ui.input.value.trim();
  if (sendMessage(question ? `read my screen: ${question}` : "read my screen")) {
    ui.input.value = "";
    autoGrow();
  }
});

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

// ---------- voice ----------
// Local speech (voice.js): the bridge turns speech into text with faster-whisper and reads
// replies aloud with Piper, both on this computer. The controls stay hidden until the server says
// it has them (pip install -e .[voice]).

const voice = window.VulcanVoice;
const voiceUi = {
  panel: $("voice-panel"),
  state: $("voice-state"),
  meter: $("mic-meter"),
  level: $("mic-level"),
  mark: $("mic-threshold"),
  wakeRow: $("wake-row"),
  wake: $("wake"),
  wakeLabel: $("wake-label"),
  partial: $("partial"),
};
let wakeOn = false;
let wakePhrase = "";
let transcribeStartedAt = null;

function speakFeed(r) {
  voice.feed(r, r.text);
}

function speakRest(r) {
  voice.finish(r, r.text);
}

function stopSpeaking() {
  voice.stopSpeaking();
}

function setSpeakOn(on) {
  voice.setSpeakOn(on);
  ui.speak.setAttribute("aria-pressed", String(on));
  try {
    localStorage.setItem("vulcan.speak", on ? "1" : "0");
  } catch {
    // Storage may be blocked; the toggle still works for this page.
  }
}

function stopListening() {
  voice.stopListening();
}

const MIC_TITLES = {
  off: "Talk to Vulcan hands-free. Your speech is turned into text on this computer.",
  blocked: "Click anywhere on the page to let the mic start.",
  waiting: "Waiting for the wake word. Click to mute the mic.",
  listening: "Listening. Just speak; click to stop.",
  hearing: "Hearing you...",
  transcribing: "Turning your speech into text...",
  error: "",
};

function voiceStateText(s) {
  switch (s) {
    case "off":
      return wakeOn ? "MIC MUTED" : "MIC OFF";
    case "blocked":
      return "CLICK TO START MIC";
    case "waiting":
      return `SAY "${wakePhrase.toUpperCase()}"`;
    case "listening":
      return "LISTENING";
    case "hearing":
      return "HEARING YOU";
    case "transcribing":
      return "TRANSCRIBING";
    default:
      return "MIC ERROR";
  }
}

voice.hooks.onListenState = (s) => {
  ui.mic.dataset.state = s;
  const on = s !== "off" && s !== "error";
  ui.mic.classList.toggle("listening", on);
  ui.mic.setAttribute("aria-pressed", String(on));
  ui.mic.textContent = s === "off" && wakeOn ? "Muted" : "Mic";
  if (MIC_TITLES[s]) ui.mic.title = MIC_TITLES[s];
  voiceUi.state.dataset.state = s;
  voiceUi.state.textContent = voiceStateText(s);
  if (s === "transcribing" && transcribeStartedAt === null) transcribeStartedAt = performance.now();
  if (s !== "transcribing" && s !== "hearing") transcribeStartedAt = null;
};

// The meter: the mic level on a log scale (speech is roughly 0.01-0.3 RMS), and a mark where
// the voice detector would count it as speech. Drawn at most once per frame.
let pendingLevel = null;
const levelPct = (rms) =>
  rms <= 0 ? 0 : Math.max(0, Math.min(100, ((Math.log10(rms) + 3) / 2.7) * 100));

voice.hooks.onLevel = (rms, threshold) => {
  const first = pendingLevel === null;
  pendingLevel = { rms, threshold };
  if (!first) return;
  requestAnimationFrame(() => {
    const { rms: level, threshold: mark } = pendingLevel;
    pendingLevel = null;
    const pct = Math.round(levelPct(level));
    voiceUi.level.style.width = `${pct}%`;
    voiceUi.meter.setAttribute("aria-valuenow", String(pct));
    voiceUi.mark.hidden = !mark;
    voiceUi.mark.style.left = `${levelPct(mark)}%`;
  });
};

voice.hooks.onPartial = (text) => {
  voiceUi.partial.textContent = text;
  voiceUi.partial.hidden = !text;
};

voice.hooks.onTranscript = (text) => {
  if (transcribeStartedAt !== null) {
    setT("t-stt", fmtMs(performance.now() - transcribeStartedAt));
    transcribeStartedAt = null;
  }
  // Anything already typed goes first, like dictating the end of a message.
  const before = ui.input.value.trim();
  ui.input.value = before ? `${before} ${text}` : text;
  autoGrow();
  // A finished utterance is sent straight away, like talking to the assistant.
  if (state.connected) ui.composer.requestSubmit();
};

voice.hooks.onSpeakingChange = (speaking) => {
  ui.speak.classList.toggle("talking", speaking);
};

voice.hooks.onSpeechLag = ({ ms, turnEnd }) => {
  setT("t-voice-lag", `${fmtMs(ms)}${turnEnd ? " (turn end)" : ""}`, ms > 500 ? "bad" : "");
};

voice.hooks.onError = (message) => {
  ui.mic.title = message;
  console.warn(`Vulcan voice: ${message}`);
};

function showWake(on) {
  wakeOn = on;
  voiceUi.wake.textContent = on ? "ON" : "OFF";
  voiceUi.wake.setAttribute("aria-pressed", String(on));
  voiceUi.wake.title = on
    ? `On: the mic stays open and Vulcan answers after "${wakePhrase}"`
    : `Off: use the Mic button to talk`;
  voice.setWakeMode(on);
}

async function setWake(on) {
  voiceUi.wake.disabled = true;
  try {
    const res = await fetch("/voice/wake", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: on }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
    showWake(body.wake_enabled === true);
    // On: open the mic and wait for the phrase. Off: back to the Mic button.
    if (wakeOn) voice.startListening();
    else stopListening();
  } catch (e) {
    voice.hooks.onError(`Wake word: ${e.message || e}`);
  } finally {
    voiceUi.wake.disabled = false;
  }
}

voice.checkAvailable().then((has) => {
  if (has.tts) {
    ui.speak.hidden = false;
    let saved = null;
    try {
      saved = localStorage.getItem("vulcan.speak");
    } catch {
      saved = null;
    }
    // Audio may only start after a click, so a saved "on" takes effect at the first click.
    voice.setSpeakOn(saved === "1");
    ui.speak.setAttribute("aria-pressed", String(saved === "1"));
    ui.speak.addEventListener("click", () => setSpeakOn(ui.speak.getAttribute("aria-pressed") !== "true"));
  }
  if (has.stt && navigator.mediaDevices && window.AudioWorkletNode) {
    ui.mic.hidden = false;
    voiceUi.panel.hidden = false;
    ui.mic.addEventListener("click", () => {
      if (voice.isListening()) voice.stopListening();
      else voice.startListening();
    });
    if (has.wake) {
      const phrase = has.wake_phrase || "the wake word";
      wakePhrase = phrase.charAt(0).toUpperCase() + phrase.slice(1); // "vulcan" -> "Vulcan"
      voiceUi.wakeLabel.textContent = `Wake word "${wakePhrase}"`;
      voiceUi.wakeRow.hidden = false;
      voiceUi.wake.addEventListener("click", () => setWake(!wakeOn));
      showWake(has.wake_enabled === true);
      if (wakeOn) voice.startListening();
    }
  }
});

// ---------- approvals ----------
// A consequential action waits on the server until the user answers here. Deny is the
// default: it has focus, Esc picks it, and no answer before the timer runs out means denied.

const approval = {
  box: $("approval"),
  cap: $("approval-cap"),
  perms: $("approval-perms"),
  args: $("approval-args"),
  timer: $("approval-timer"),
  deny: $("approval-deny"),
  approve: $("approval-approve"),
  queue: [], // requests waiting for an answer, oldest first
  tick: null,
  shown: null, // request_id of the request on screen: the only one a click can answer
};

// Approve stays disabled briefly after a new request appears, so a click meant for the
// previous card can't approve this one.
const APPROVE_ARM_MS = 800;

function queueApproval(request) {
  if (approval.queue.some((r) => r.request_id === request.request_id)) return;
  approval.queue.push(request);
  if (approval.queue.length === 1) showApproval();
}

function showApproval() {
  clearInterval(approval.tick);
  const request = approval.queue[0];
  if (!request) {
    approval.box.hidden = true;
    approval.shown = null;
    ui.input.focus();
    return;
  }
  approval.cap.textContent = request.capability;
  $("approval-why").hidden = request.chosen_by_model !== true;
  approval.perms.replaceChildren(
    ...request.permissions.map((p) => {
      const chip = document.createElement("li");
      chip.className = "perm consequential";
      chip.textContent = p;
      return chip;
    }),
  );
  const args = request.arguments || {};
  approval.args.textContent = Object.keys(args).length ? JSON.stringify(args, null, 2) : "(no arguments)";
  const countdown = () => {
    const secs = Math.max(0, Math.ceil(request.expires_at - Date.now() / 1000));
    approval.timer.textContent = `denied automatically in ${secs}s`;
  };
  countdown();
  approval.tick = setInterval(countdown, 250);
  approval.box.hidden = false;
  if (approval.shown !== request.request_id) {
    approval.shown = request.request_id;
    approval.approve.disabled = true;
    setTimeout(() => {
      if (approval.shown === request.request_id) approval.approve.disabled = false;
    }, APPROVE_ARM_MS);
  }
  approval.deny.focus();
}

function answerApproval(approved) {
  const request = approval.queue[0];
  if (!request || request.request_id !== approval.shown || !state.connected) return;
  if (approved && approval.approve.disabled) return;
  state.ws.send(
    JSON.stringify({
      type: "approval_response",
      id: `a${state.nextId++}`,
      request_id: request.request_id,
      approved,
    }),
  );
}

function approvalResolved(m) {
  const request = approval.queue.find((r) => r.request_id === m.request_id);
  approval.queue = approval.queue.filter((r) => r.request_id !== m.request_id);
  if (request) {
    const why = { answered: "", timeout: " (no answer in time)", no_one_to_ask: "", shutdown: " (Vulcan shut down)" };
    const line = addLine("approval", "ACTION", `${request.capability} ${m.approved ? "approved" : "denied"}${why[m.reason] || ""}`);
    line.classList.add(m.approved ? "approved" : "denied");
    if (m.approved && request.capability === "screen.read") {
      const secs = Number((request.arguments || {}).delay_seconds ?? 3);
      setMeta(line, `switch to the window you want read - reading it in ${secs}s`);
    }
  }
  showApproval();
}

approval.deny.addEventListener("click", () => answerApproval(false));
approval.approve.addEventListener("click", () => answerApproval(true));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    stopSpeaking();
    stopListening();
    if (!approval.box.hidden) answerApproval(false);
  }
});

tickClock();
setInterval(tickClock, 1000);
ui.input.focus();
connect();
