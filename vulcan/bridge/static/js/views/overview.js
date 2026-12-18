// 01 Overview: the AI core, the operating state, quick actions and the dashboard widgets.
// Widgets only show what the bridge reported; each one redraws when its data changes.

import { $, api, bus, button, clockTime, count, el, fmtBytes, fmtDuration, fmtMs, fmtWhen, prefs, store } from "../core.js";
import { isOnline } from "../link.js";
import { answer, isArmed, secondsLeft } from "../approvals.js";
import { sendMessage } from "./assistant.js";
import { assignments } from "./agents.js";
import { WF_STATUS, selectWorkflow } from "./workflows.js";
import { reminderAction, untilText } from "../reminders.js";

function go(hash) {
  location.hash = hash;
}

function kv(rows) {
  const dl = el("dl", "kv");
  for (const [k, v, tone] of rows) dl.append(el("dt", "", k), el("dd", tone ? `tone-${tone}` : "", v === null || v === undefined ? "-" : String(v)));
  return dl;
}

function counts(items) {
  const box = el("div", "counts");
  for (const [label, value, tone] of items) {
    const d = el("div");
    d.append(el("b", tone ? `tone-${tone}` : "", String(value)), el("span", "", label));
    box.append(d);
  }
  return box;
}

const link = (label, hash) => button(label, { className: "ghost small widget-link", onClick: () => go(hash) });

// id -> [title, render() -> children]
export const WIDGETS = {
  system: ["System overview", () => {
    const s = store.status || {};
    return [kv([
      ["Bridge", store.link === "online" ? "linked" : store.link, store.link === "online" ? "ok" : "bad"],
      ["Ollama", s.ollama_online === undefined ? "-" : s.ollama_online ? "online" : "offline", s.ollama_online ? "ok" : s.ollama_online === false ? "bad" : ""],
      ["Model", s.model],
      ["Page open", fmtDuration((Date.now() - store.startedAt) / 1000)],
      ["State", $("pill-state").querySelector("span").textContent],
    ]), link("System Monitor", "#monitor")];
  }],
  performance: ["AI performance", () => {
    const m = store.chat.lastMetrics;
    if (!m) return [el("p", "empty", "No reply yet this session."), link("Model monitor", "#monitor/model")];
    return [kv([
      ["First token", fmtMs(m.time_to_first_token_ms)],
      ["Total", fmtMs(m.total_ms)],
      ["Chunks", m.chunks],
      ["Memories recalled", m.memory_hits],
      ["Vault notes", m.vault_notes],
      ["Finished", clockTime(new Date(m.at))],
    ]), link("Model monitor", "#monitor/model")];
  }],
  memory: ["Memory", () => {
    const s = store.status || {};
    return [kv([
      ["Long-term memories", s.memories],
      ["Saved messages", s.saved_turns],
      ["Search index", s.memory_vectors == null ? "off" : s.memory_vectors, s.memory_vectors == null ? "warn" : ""],
      ["Vault chunks", s.vault_chunks == null ? "off" : s.vault_chunks],
      ["Waiting to extract", s.pending_memory, s.pending_memory > 0 ? "warn" : ""],
      ["Database", s.db_bytes === undefined ? "-" : fmtBytes(s.db_bytes)],
    ]), link("Memory", "#memory")];
  }],
  workflows: ["Workflows", () => {
    const w = store.workflows;
    const by = (st) => w.filter((x) => x.status === st).length;
    const children = [counts([
      ["active", by("running") + by("paused"), by("running") ? "hot" : ""],
      ["need you", by("failed") + by("review"), by("failed") + by("review") ? "warn" : ""],
      ["done", by("done"), ""],
      ["aborted", by("aborted"), ""],
    ])];
    const list = el("ul", "mini-list");
    for (const wf of w.slice(0, 3)) {
      const li = el("li");
      const [label] = WF_STATUS[wf.status] || [wf.status];
      li.append(el("time", "", label), el("span", "t", wf.goal));
      li.style.cursor = "pointer";
      li.addEventListener("click", () => {
        selectWorkflow(wf.id);
        go("#workflows");
      });
      list.append(li);
    }
    if (!w.length) list.append(el("li", "empty", "None yet."));
    children.push(list, link("Workflows", "#workflows"));
    return children;
  }],
  agents: ["Agents", () => {
    const by = assignments();
    const list = el("ul", "mini-list");
    let any = false;
    for (const [agent, items] of by) {
      const running = items.find((x) => x.step.status === "running");
      const review = items.find((x) => x.step.status === "review");
      const li = el("li");
      li.append(el("time", "", agent), el("span", "t", running ? `working: ${running.step.title}` : review ? `awaiting review: ${review.step.title}` : `${count(items.length, "step", "steps")}, idle`));
      list.append(li);
      any = true;
    }
    if (!any) list.append(el("li", "empty", "No delegated work in the latest workflows."));
    return [list, link("Agents", "#agents")];
  }],
  approvals: ["Pending approvals", () => {
    if (!store.approvals.length) return [el("p", "empty", "Nothing is waiting for you."), link("Approval center", "#capabilities/approvals")];
    const r = store.approvals[0];
    const box = el("div");
    box.append(el("div", "approval-cap", r.capability), el("p", "muted small", `${r.permissions.join(", ")} - ${secondsLeft(r)}s left${store.approvals.length > 1 ? ` - ${store.approvals.length - 1} more waiting` : ""}`));
    const row = el("div", "row");
    row.append(
      button("Deny", { onClick: () => answer(r.request_id, false) }),
      button("Approve", { className: "primary", disabled: !isArmed(r.request_id), onClick: () => answer(r.request_id, true) }),
    );
    return [box, row, link("Approval center", "#capabilities/approvals")];
  }],
  reminders: ["Reminders & timers", () => {
    const list = el("ul", "mini-list");
    for (const r of store.reminders.slice(0, 6)) {
      const li = el("li");
      li.append(
        el("time", "", untilText(r.due)),
        el("span", "t", `${r.kind === "timer" ? "Timer: " : ""}${r.repeat ? "\u21bb " : ""}${r.text}`),
        button("x", { className: "ghost small reminder-x", title: `Cancel ${r.kind} ${r.reminder_id}`, onClick: () => reminderAction("cancel", r.reminder_id) }),
      );
      li.title = `${r.reminder_id}. ${r.text} (${r.repeat ? `${r.repeat}, next ` : ""}${new Date(r.due * 1000).toLocaleString()})`;
      list.append(li);
    }
    if (!store.reminders.length) list.append(el("li", "empty", 'None set. Say "remind me in 10 minutes to ..." or "set a timer for 5 minutes".'));
    const more = store.reminders.length > 6 ? [el("p", "muted small", `${store.reminders.length - 6} more: say "list reminders".`)] : [];
    return [list, ...more, button("Morning brief", { className: "ghost small widget-link", onClick: () => {
      if (sendMessage("morning brief")) go("#assistant");
    } })];
  }],
  lists: ["Lists", () => {
    const names = Object.keys(lists).filter((n) => lists[n].length);
    if (!names.length) return [el("p", "empty", 'No lists yet. Say "add milk to my shopping list".')];
    const box = el("div");
    for (const name of names.slice(0, 3)) {
      const items = lists[name];
      box.append(el("div", "approval-cap", `${name} (${items.length})`));
      const list = el("ul", "mini-list");
      for (const item of items.slice(0, 5)) {
        const li = el("li");
        li.append(el("span", "t", item));
        list.append(li);
      }
      if (items.length > 5) list.append(el("li", "empty", `${items.length - 5} more: say "what's on my ${name} list".`));
      box.append(list);
    }
    if (names.length > 3) box.append(el("p", "muted small", `${names.length - 3} more lists: say "what lists do I have".`));
    return [box];
  }],
  activity: ["Recent activity", () => {
    const entries = (store.status && store.status.life_log) || [];
    const list = el("ul", "mini-list");
    for (const e of entries.slice(0, 6)) {
      const li = el("li", e.result === "ok" ? "" : "not-ok");
      li.append(el("time", "", fmtWhen(e.timestamp)), el("span", "t", e.action));
      li.title = `${e.action} (${e.result})`;
      list.append(li);
    }
    if (!entries.length) list.append(el("li", "empty", "Nothing yet."));
    return [list, link("Activity", "#activity")];
  }],
};

export const DEFAULT_WIDGETS = ["system", "performance", "approvals", "reminders", "lists", "memory", "workflows", "agents", "activity"];

export function widgetOrder() {
  const saved = prefs.get("widgets");
  const list = Array.isArray(saved) ? saved.filter((w) => WIDGETS[w.id]) : [];
  for (const id of DEFAULT_WIDGETS) if (!list.some((w) => w.id === id)) list.push({ id, visible: true });
  return list;
}

const nodes = new Map();

function drawWidget(id) {
  const node = nodes.get(id);
  if (!node) return;
  const [title, render] = WIDGETS[id];
  const head = el("div", "panel-head");
  head.append(el("h2", "", title));
  node.replaceChildren(head, ...render());
}

export function layoutWidgets() {
  const box = $("widgets");
  nodes.clear();
  box.replaceChildren();
  for (const w of widgetOrder()) {
    if (!w.visible) continue;
    const node = el("section", "panel widget");
    node.dataset.widget = w.id;
    nodes.set(w.id, node);
    box.append(node);
    drawWidget(w.id);
  }
}

// Lists (GET /hud/lists), read again after each reply, since a reply may have changed one.
let lists = {};
async function loadLists() {
  try {
    lists = (await api("/hud/lists")).lists || {};
  } catch {
    return;
  }
  drawWidget("lists");
}
bus.on("reply_end", loadLists);
bus.on("link", ({ kind }) => {
  if (kind === "online") loadLists();
});

// Which widgets each event touches, so only those redraw.
const WATCH = {
  "msg:status": ["system", "memory", "activity"],
  link: ["system"],
  opstate: ["system"],
  reply_end: ["performance"],
  "msg:workflows": ["workflows", "agents"],
  approvals: ["approvals"],
  reminders: ["reminders"],
  "reminders:tick": ["reminders"],
};
for (const [event, ids] of Object.entries(WATCH)) bus.on(event, () => ids.forEach(drawWidget));
bus.on("approvals:tick", () => drawWidget("approvals"));
bus.on("prefs", ({ key }) => {
  if (key === "widgets") layoutWidgets();
});

// ---------- hero ----------

function drawHero() {
  const s = store.status || {};
  $("hero-model").textContent = s.model || "-";
  const m = store.chat.lastMetrics;
  $("hero-last").textContent = m ? `${fmtMs(m.total_ms)} at ${clockTime(new Date(m.at))}` : "-";
}
bus.on("msg:status", drawHero);
bus.on("reply_end", drawHero);

$("command-bar").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("command-input");
  if (sendMessage(input.value)) {
    input.value = "";
    go("#assistant");
  }
});
bus.on("link", ({ kind }) => {
  $("command-send").disabled = kind !== "online";
});

// Quick actions route through the same commands as the palette (hud.js registers them).
$("quick").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-action]");
  if (b) bus.emit("action", b.dataset.action);
});

export function tickOverview() {
  if (!$("hero-uptime")) return;
  $("hero-uptime").textContent = fmtDuration((Date.now() - store.startedAt) / 1000);
}

layoutWidgets();
drawHero();
export { isOnline };
