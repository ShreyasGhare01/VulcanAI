// Notification center: what changed that the user may want to know, from real events only
// (approvals, workflow outcomes, agent output waiting for review, the link, Ollama, memory
// problems). Kept for this page's life; nothing is stored.

import { $, bus, button, el, fmtWhen, store, toast } from "./core.js";

const notes = []; // { id, at, text, tone, hash, read }
let seq = 0;
const ui = { drawer: $("notes"), list: $("notes-list"), count: $("bell-count"), bell: $("open-notes") };

export function notify(text, tone = "", hash = null, { quiet = false } = {}) {
  notes.unshift({ id: ++seq, at: Date.now(), text, tone, hash, read: false });
  notes.length = Math.min(notes.length, 60);
  if (!quiet) toast(text, tone);
  draw();
}

function draw() {
  const unread = notes.filter((n) => !n.read).length;
  ui.count.hidden = !unread;
  ui.count.textContent = String(unread);
  if (!notes.length) {
    ui.list.replaceChildren(el("li", "empty", "Nothing new."));
    return;
  }
  ui.list.replaceChildren(
    ...notes.map((n) => {
      const li = el("li", `note-item ${n.tone}${n.read ? "" : " unread"}`);
      const body = el("div");
      body.append(el("div", "note-text", n.text), el("div", "item-meta", fmtWhen(n.at / 1000)));
      if (n.hash) body.append(button("Open", { className: "small", onClick: () => { location.hash = n.hash; close(); } }));
      li.append(el("i"), body);
      return li;
    }),
  );
}

function open() {
  ui.drawer.hidden = false;
  draw();
  for (const n of notes) n.read = true;
  ui.count.hidden = true;
}

function close() {
  ui.drawer.hidden = true;
  draw();
}

ui.bell.addEventListener("click", (e) => {
  e.stopPropagation();
  if (ui.drawer.hidden) open();
  else close();
});
$("notes-clear").addEventListener("click", () => {
  notes.length = 0;
  draw();
});
document.addEventListener("click", (e) => {
  if (!ui.drawer.hidden && !ui.drawer.contains(e.target) && e.target !== ui.bell) close();
});
bus.on("escape", close);

// ---------- sources ----------

bus.on("msg:approval_request", (r) => notify(`Approval needed: ${r.capability}`, "warn", "#capabilities/approvals", { quiet: true }));

// Workflow and step transitions since the last update.
let known = null; // workflow id -> { status, steps: { step_id: status } }
bus.on("msg:workflows", (m) => {
  const next = new Map();
  for (const wf of m.workflows || []) {
    next.set(wf.id, { status: wf.status, steps: Object.fromEntries(wf.steps.map((s) => [s.step_id, s.status])) });
    if (known === null) continue; // the first list is history, not news
    const before = known.get(wf.id);
    if (before && before.status === wf.status) {
      for (const s of wf.steps) {
        if (s.status === "review" && before.steps[s.step_id] !== "review") {
          notify(`${s.agent ? `The ${s.agent}` : "A step"} wrote "${s.title}": waiting for your review`, "warn", "#workflows");
        }
      }
      continue;
    }
    if (wf.status === "done") notify(`Workflow finished: ${wf.goal}`, "ok", "#workflows");
    else if (wf.status === "failed") notify(`Workflow needs you (a step failed): ${wf.goal}`, "bad", "#workflows");
    else if (wf.status === "review") notify(`Waiting for your review: ${wf.goal}`, "warn", "#workflows");
    else if (!before && wf.status === "running") notify(`Workflow started: ${wf.goal}`, "", "#workflows", { quiet: true });
  }
  known = next;
});

let wasOnline = false;
bus.on("link", ({ kind }) => {
  if (kind === "online") {
    if (wasOnline === "lost") notify("Link to Vulcan restored.", "ok");
    wasOnline = true;
  } else if (kind === "offline" && wasOnline === true) {
    wasOnline = "lost";
    notify("Link to Vulcan lost. Retrying.", "bad", "#monitor/diagnostics");
  } else if (kind === "locked") {
    notify("Locked: open the link Vulcan printed when it started.", "bad");
  }
});

let ollama = null;
let pending = null;
bus.on("msg:status", (m) => {
  if (ollama === true && m.ollama_online === false) notify("Ollama went offline. Replies will fail until it's back.", "bad", "#monitor/model");
  if (ollama === false && m.ollama_online === true) notify("Ollama is back online.", "ok");
  ollama = m.ollama_online;
  if (pending !== null && m.pending_memory > pending) notify(`Memory extraction failed for a reply; it will be retried (${m.pending_memory} waiting).`, "warn", "#memory/diagnostics");
  pending = m.pending_memory;
});

bus.on("problems", (problems) => {
  const p = problems[0];
  if (p && p.source === "reply") notify(`A reply failed: ${p.message}`, "bad", "#monitor/diagnostics", { quiet: true });
});

draw();
export { store };
