// 02 Assistant: the conversation (streamed replies), the composer and its tools (Mic, Voice,
// Screen, Claude), new conversations and the archive of saved chats.

import { $, api, bus, button, clockTime, copyText, el, fmtMs, fmtWhen, noteProblem, store, toast } from "../core.js";
import { isOnline, newId, pollStatus, send } from "../link.js";

const ui = {
  log: $("log"),
  input: $("input"),
  send: $("send"),
  composer: $("composer"),
  claude: $("claude"),
  screen: $("screen"),
};
const chat = store.chat;
let thinkTimer = null;
let historyShown = false;
let lastQuestion = "";

// ---------- transcript ----------

// Follows new messages unless the user has scrolled up to read. Tracked from scrolling (not
// measured when a message arrives) so it also holds while the view is hidden.
let following = true;

function toBottom() {
  ui.log.scrollTop = ui.log.scrollHeight;
}

ui.log.addEventListener("scroll", () => {
  if (ui.log.clientHeight === 0) return; // hidden
  const { scrollTop, scrollHeight, clientHeight } = ui.log;
  following = scrollHeight - scrollTop - clientHeight < 80;
});

bus.on("view", ({ view }) => {
  if (view !== "assistant") return;
  if (following) requestAnimationFrame(toBottom);
  loadArchive(); // Replies (from this page or another) are saved after the page loaded.
});

function addLine(kind, who, text, { after = null, when = null } = {}) {
  const follow = following;
  const line = el("article", `msg msg-${kind}`);
  const label = el("header", "who");
  label.append(el("span", "", who));
  const stamp = el("time", "", clockTime(when || new Date()));
  stamp.dateTime = (when || new Date()).toISOString();
  label.append(stamp);
  const body = el("div", "body", text);
  const meta = el("footer", "meta");
  line.append(label, body, meta);
  if (after) after.after(line);
  else ui.log.append(line);
  if (follow) toBottom();
  return line;
}

// A line Vulcan says on its own (a reminder going off, the morning brief), not a reply.
export function addNotice(text, meta = "") {
  const line = addLine("vulcan", "VULCAN", text);
  line.classList.add("notice");
  if (meta) setMeta(line, meta);
  return line;
}

function setMeta(line, text) {
  line.querySelector(".meta").textContent = text;
}

function changed() {
  bus.emit("chat", chat);
}

function startThinking(r) {
  stopThinking();
  const tick = () => {
    r.forgingSecs = (performance.now() - r.startedAt) / 1000;
    // A reply waiting for background work to stop says what that is ("Reading chat history").
    const doing = r.status ? `${r.status}, then forging a reply...` : "forging a reply...";
    r.body.dataset.thinking = `${doing} ${r.forgingSecs.toFixed(1)}s`;
    bus.emit("forging", r.forgingSecs);
  };
  tick();
  thinkTimer = setInterval(tick, 100);
}

function stopThinking() {
  if (thinkTimer) clearInterval(thinkTimer);
  thinkTimer = null;
}

// Replies in progress are lost when the link drops. The bridge still finishes them (and their
// memory work), but there is nowhere to send them.
function interruptInFlight() {
  stopThinking();
  for (const id of [chat.current, ...chat.waiting]) {
    if (id === null) continue;
    const r = chat.replies.get(id);
    if (!r) continue;
    const line = r.line || r.userLine;
    if (r.body) delete r.body.dataset.thinking;
    line.classList.add("interrupted");
    setMeta(line, "link lost - reply interrupted");
  }
  chat.current = null;
  chat.waiting = [];
  changed();
}

// ---------- protocol ----------

bus.on("link", ({ kind }) => {
  const online = kind === "online";
  ui.send.disabled = !online;
  ui.claude.disabled = !online;
  ui.screen.disabled = !online;
  $("new-conversation").disabled = !online;
  if (!online) interruptInFlight();
  else loadArchive();
});

// Saved exchanges from before a reload or restart. Only shown once per page: after a
// reconnect, the log already holds them.
bus.on("msg:history", (m) => {
  chat.history = m.turns || [];
  if (historyShown) return;
  historyShown = true;
  if (chat.history.length) ui.log.append(el("div", "divider", "Saved chat"));
  for (const t of chat.history) {
    const when = new Date(t.timestamp * 1000);
    addLine("user", "YOU", t.user, { when }).classList.add("history");
    addLine("vulcan", "VULCAN", t.assistant, { when }).classList.add("history");
    lastQuestion = t.user;
  }
  ui.log.scrollTop = ui.log.scrollHeight;
  changed();
});

bus.on("msg:reply_start", (m) => {
  const r = chat.replies.get(m.id);
  if (!r) return;
  chat.waiting = chat.waiting.filter((id) => id !== m.id);
  chat.current = m.id;
  r.startedAt = performance.now();
  setMeta(r.userLine, "");
  // Directly under its own question, even if later questions were sent meanwhile.
  r.line = addLine("vulcan", "VULCAN", "", { after: r.userLine });
  r.body = r.line.querySelector(".body");
  startThinking(r);
  changed();
});

bus.on("msg:reply_status", (m) => {
  const r = chat.replies.get(m.id);
  if (r && typeof m.text === "string") r.status = m.text;
});

bus.on("msg:token", (m) => {
  const r = chat.replies.get(m.id);
  if (!r || !r.body) return;
  const first = r.firstTokenAt === undefined;
  if (first) {
    r.firstTokenAt = performance.now();
    stopThinking();
    delete r.body.dataset.thinking;
  }
  const follow = following;
  r.chunks += 1;
  r.text += m.text;
  r.body.textContent = r.text;
  if (follow) toBottom();
  bus.emit("token", r);
  if (first) changed();
});

bus.on("msg:reply_end", (m) => {
  const r = chat.replies.get(m.id);
  if (!r) return;
  stopThinking();
  if (r.body) delete r.body.dataset.thinking;
  const t = m.metrics || {};
  setMeta(r.line, `${m.stopped ? "stopped - " : ""}first token ${fmtMs(t.time_to_first_token_ms)} / total ${fmtMs(t.total_ms)}`);
  if (m.stopped) r.line.classList.add("interrupted");
  chat.current = null;
  chat.lastMetrics = { ...t, chunks: r.chunks, chars: r.text.length, at: Date.now(), question: r.question };
  chat.metricsLog = [...(chat.metricsLog || []), chat.lastMetrics].slice(-30);
  bus.emit("reply_end", { r, metrics: chat.lastMetrics });
  changed();
  // Memory extraction for this reply has just been queued.
  setTimeout(() => {
    pollStatus();
    loadArchive();
  }, 1500);
});

bus.on("msg:error", (m) => {
  const id = String(m.id);
  // Errors about switches and other controls are shown by their own modules.
  if (/^(skill-|refl-|wf-|a-|conv-)/.test(id)) {
    noteProblem("bridge", m.message);
    return;
  }
  const r = chat.replies.get(m.id);
  stopThinking();
  const line = r && r.line ? r.line : addLine("error", "ERROR", "");
  if (r && r.body) delete r.body.dataset.thinking;
  line.classList.add("failed");
  setMeta(line, `error: ${m.message}`);
  if (r) {
    chat.waiting = chat.waiting.filter((x) => x !== m.id);
    if (chat.current === m.id) chat.current = null;
  }
  store.lastError = { at: Date.now(), message: m.message };
  noteProblem("reply", m.message);
  changed();
});

// ---------- sending ----------

export function sendMessage(text) {
  if (!isOnline() || !text.trim()) return false;
  const id = newId();
  bus.emit("before-send");
  const userLine = addLine("user", "YOU", text);
  chat.sent += 1;
  chat.replies.set(id, { userLine, sentAt: performance.now(), chunks: 0, text: "", question: text });
  // Anything already ahead in line means this one waits its turn.
  if (chat.current !== null || chat.waiting.length) setMeta(userLine, "queued");
  chat.waiting.push(id);
  send({ type: "user_message", id, text });
  lastQuestion = text;
  changed();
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

export function focusInput() {
  ui.input.focus();
}

// Speech turned into text (Voice): anything already typed goes first, like dictating the end
// of a message, and a finished utterance is sent straight away.
bus.on("voice:transcript", (text) => {
  const before = ui.input.value.trim();
  ui.input.value = before ? `${before} ${text}` : text;
  autoGrow();
  if (isOnline()) ui.composer.requestSubmit();
});

// ---------- new conversation ----------
// Queued like a message: the reply in progress finishes first. The model's context then starts
// empty; long-term memories and saved chats are kept.

export function newConversation() {
  if (!isOnline()) return false;
  send({ type: "new_conversation", id: newId("conv-") });
  return true;
}

$("new-conversation").addEventListener("click", newConversation);

bus.on("msg:conversation_started", () => {
  ui.log.append(el("div", "divider", `New conversation, ${clockTime(new Date())}. Vulcan doesn't see the messages above any more; its memories carry over.`));
  ui.log.scrollTop = ui.log.scrollHeight;
  toast("New conversation started.", "ok");
  loadArchive();
});

// ---------- send to Claude ----------
// Vulcan prepares the prompt, and the user sends it in claude.ai themselves or, with the claude
// skill on, has Vulcan ask Claude and show the answer here (after the approval pop-up). Nothing
// leaves this machine until they do one of those.

export const CLAUDE_URL = "https://claude.ai/new";
// claude.ai fills its message box from ?q= (it cuts the text at about 14,000 characters), so
// longer prompts are only copied.
const PREFILL_MAX = 12000;
const PICK_UP = "Please pick up this conversation and help me with my last question.";

const handoffs = new Map(); // id -> the question

function requestHandoff() {
  const typed = ui.input.value.trim();
  // With an empty box the chat itself is the question.
  const text = typed || (lastQuestion ? PICK_UP : "");
  if (!isOnline() || !text) {
    ui.input.focus();
    return;
  }
  const id = newId("h");
  handoffs.set(id, text);
  send({ type: "claude_handoff", id, text, include_chat: true });
  if (typed) {
    ui.input.value = "";
    autoGrow();
  }
}

bus.on("msg:claude_handoff", (m) => {
  const line = addLine("claude", "FOR CLAUDE", m.prompt);
  const parts = [];
  if (m.chat_turns) parts.push(`the last ${m.chat_turns} exchange${m.chat_turns === 1 ? "" : "s"}`);
  if (m.memories) parts.push(`${m.memories} memor${m.memories === 1 ? "y" : "ies"}`);
  if (m.vault_notes) parts.push(`${m.vault_notes} vault note${m.vault_notes === 1 ? "" : "s"}`);
  const added = parts.length ? `adds ${parts.join(", ")}` : "no extra context found";
  // The leak guard hid keys, codes or card numbers before this left Vulcan.
  const hidden = m.hidden ? ` - ${m.hidden}` : "";
  setMeta(line, `${added}${hidden} - nothing is sent yet`);
  const prefill = m.prompt.length <= PREFILL_MAX;
  const b = button("Send to Claude", {
    className: "handoff primary",
    title: prefill
      ? "Open claude.ai with this prompt filled in (it's copied too). You press send there."
      : "Copy this prompt and open claude.ai to paste it",
    onClick: () => {
      // Copy first, while this page still has focus; then open Claude in a new tab.
      const opened = "opened in Claude with the prompt filled in - check it and press send there";
      copyText(m.prompt, ui.input).then(
        () => setMeta(line, prefill ? `${opened} (also copied)` : "copied - paste it into Claude"),
        () => setMeta(line, prefill ? opened : "couldn't copy automatically - select the text above and copy it"),
      );
      const url = prefill ? `${CLAUDE_URL}?q=${encodeURIComponent(m.prompt)}` : CLAUDE_URL;
      window.open(url, "_blank", "noopener");
    },
  });
  line.append(b);
  const question = handoffs.get(m.id);
  handoffs.delete(m.id);
  if (question && store.skills.some((s) => s.name === "claude" && s.enabled)) {
    line.append(
      button("Ask Claude here", {
        className: "handoff",
        title: "Vulcan asks Claude on your plan and shows the answer here, after you approve the text",
        onClick: () => sendMessage(`ask claude about this chat: ${question}`),
      }),
    );
  }
});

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

// ---------- approvals, as they're answered ----------

bus.on("approval:resolved", ({ request, m }) => {
  const why = { answered: "", timeout: " (no answer in time)", no_one_to_ask: "", shutdown: " (Vulcan shut down)" };
  const line = addLine("approval", "ACTION", `${request.capability} ${m.approved ? "approved" : "denied"}${why[m.reason] || ""}`);
  line.classList.add(m.approved ? "approved" : "denied");
  if (m.approved && request.capability === "screen.read") {
    const secs = Number((request.arguments || {}).delay_seconds ?? 3);
    setMeta(line, `switch to the window you want read - reading it in ${secs}s`);
  }
});

// ---------- chat state line ----------

bus.on("opstate", ({ label }) => {
  $("chat-state").textContent = label;
});

// ---------- archive ----------

const archive = { list: $("archive-list"), search: $("archive-search"), current: null, items: [] };
let archiveTimer = null;

export async function loadArchive(query = archive.search.value.trim()) {
  if (!isOnline()) return;
  try {
    const body = await api(`/hud/conversations${query ? `?q=${encodeURIComponent(query)}` : ""}`);
    archive.current = body.current;
    archive.items = body.conversations || [];
    bus.emit("conversations", archive);
    drawArchive();
  } catch (e) {
    noteProblem("archive", e.message);
  }
}

function drawArchive() {
  if (!archive.items.length) {
    archive.list.replaceChildren(el("li", "empty", archive.search.value ? "No saved chat matches." : "No saved chats yet."));
    return;
  }
  archive.list.replaceChildren(
    ...archive.items.map((c) => {
      const li = el("li");
      const b = button("", { className: "item", onClick: () => openConversation(c) });
      const isCurrent = c.session_id === archive.current;
      b.append(el("span", "item-title", c.first_message || "(empty)"));
      b.append(el("span", "item-meta", `${fmtWhen(c.updated_at)} - ${c.turns} message${c.turns === 1 ? "" : "s"}${isCurrent ? " - current" : ""}`));
      if (isCurrent) b.setAttribute("aria-current", "true");
      li.append(b);
      return li;
    }),
  );
}

archive.search.addEventListener("input", () => {
  clearTimeout(archiveTimer);
  archiveTimer = setTimeout(() => loadArchive(), 250);
});
$("archive-refresh").addEventListener("click", () => loadArchive());

// A saved conversation in a read-only viewer.
export async function openConversation(c) {
  const viewer = $("viewer");
  const body = $("viewer-body");
  $("viewer-title").textContent = `${fmtWhen(c.created_at)} - ${c.turns} message${c.turns === 1 ? "" : "s"}${c.session_id === archive.current ? " (current conversation)" : ""}`;
  body.replaceChildren(el("p", "empty", "Loading..."));
  viewer.hidden = false;
  $("viewer-close").focus();
  try {
    const { turns } = await api(`/hud/conversations/${encodeURIComponent(c.session_id)}`);
    body.replaceChildren();
    for (const t of turns) {
      const when = new Date(t.timestamp * 1000);
      for (const [kind, who, text] of [["user", "YOU", t.user], ["vulcan", "VULCAN", t.assistant]]) {
        const line = el("article", `msg msg-${kind}`);
        const head = el("header", "who");
        head.append(el("span", "", who), el("time", "", fmtWhen(t.timestamp)));
        line.append(head, el("div", "body", text));
        line.title = when.toLocaleString();
        body.append(line);
      }
    }
    if (!turns.length) body.append(el("p", "empty", "This conversation has no saved messages."));
  } catch (e) {
    body.replaceChildren(el("p", "empty", `Couldn't load it: ${e.message}`));
  }
}

function closeViewer() {
  $("viewer").hidden = true;
}
$("viewer-close").addEventListener("click", closeViewer);
$("viewer").addEventListener("click", (e) => {
  if (e.target === $("viewer")) closeViewer();
});
bus.on("escape", closeViewer);
