// 05 Memory: what Vulcan keeps. Counts come from the status message; memories, saved chats and
// memory events from the read-only /hud endpoints. Nothing here edits or deletes a memory.

import { $, api, bus, button, el, fmtBytes, fmtWhen, noteProblem, stat, store } from "../core.js";
import { isOnline } from "../link.js";
import { lifeLog, loadLifeLog } from "./activity.js";

let memories = [];
let category = "all";
let selected = null;

function n(v) {
  return v === null || v === undefined ? "-" : String(v);
}

function drawOverview() {
  const s = store.status || {};
  const m = store.chat.lastMetrics;
  $("mem-overview").replaceChildren(
    stat("Long-term memories", n(s.memories), "facts the Memory Council kept"),
    stat("Saved chat messages", n(s.saved_turns), "every exchange, as shown"),
    stat("Search index", s.memory_vectors == null ? "off" : String(s.memory_vectors), s.memory_vectors == null ? "Chroma unavailable: search falls back to SQLite" : "memories in Chroma", s.memory_vectors == null ? "warn" : ""),
    stat("Waiting for extraction", n(s.pending_memory), "turns whose memory extraction will be retried", s.pending_memory > 0 ? "warn" : ""),
    stat("Rolling summary", s.summary_updated == null ? "none yet" : fmtWhen(s.summary_updated), "updated every 10 turns", "", true),
    stat("Recalled into the last reply", m ? n(m.memory_hits) : "-", m ? `vault notes: ${n(m.vault_notes)}` : "no reply yet this session"),
    stat("Database size", s.db_bytes === undefined ? "-" : fmtBytes(s.db_bytes), "SQLite, on this computer"),
  );
  const vaultOn = store.system ? store.system.knowledge_vault : s.vault_chunks != null;
  $("mem-vault").replaceChildren(
    stat("Knowledge vault", vaultOn ? "connected" : "off", vaultOn ? "read-only source for replies" : "set VULCAN_KNOWLEDGE_VAULT_PATH to use your notes", vaultOn ? "ok" : "off"),
    stat("Indexed chunks", s.vault_chunks == null ? "-" : String(s.vault_chunks), "pieces of your notes in the search index"),
    stat("Used in the last reply", m ? n(m.vault_notes) : "-", "notes with a snippet in the prompt (up to 3)"),
    stat("Rechecked", vaultOn ? "every 60 s" : "-", "changed notes are re-indexed in the background", "", true),
  );
  $("mem-vault").append(el("p", "note", "Vulcan only ever reads this vault. The one writer is the vaultwriter skill: append-only, off by default, approval for each write."));
  $("mem-diag").replaceChildren(
    stat("SQLite", s.db_bytes === undefined ? "-" : "OK", s.db_bytes === undefined ? "" : fmtBytes(s.db_bytes), s.db_bytes === undefined ? "" : "ok"),
    stat("ChromaDB", s.memory_vectors == null ? "unavailable" : "available", s.memory_vectors == null ? "memory search uses SQLite instead" : `${s.memory_vectors} memory vectors`, s.memory_vectors == null ? "warn" : "ok"),
    stat("Extraction queue", n(s.pending_memory), "retried at most 3 times each", s.pending_memory > 0 ? "warn" : "ok"),
  );
}

function drawErrors() {
  const bad = lifeLog().filter((e) => e.subsystem === "memory" && e.result !== "ok").slice(0, 30);
  const list = $("mem-errors");
  if (!bad.length) list.replaceChildren(el("li", "empty", "None in the Life Log."));
  else list.replaceChildren(...bad.map((e) => {
    const li = el("li");
    li.style.padding = "8px 4px";
    li.append(el("div", "item-title", e.action), el("div", "item-meta", `${fmtWhen(e.timestamp)} - ${e.result} - ${e.summary}`));
    return li;
  }));
}

// ---------- long-term memory ----------

export async function loadMemories() {
  if (!isOnline()) return;
  try {
    memories = (await api("/hud/memories")).memories || [];
    drawMemories();
  } catch (e) {
    noteProblem("memory", e.message);
  }
}

function drawMemories() {
  const cats = ["all", ...new Set(memories.map((m) => m.category).filter(Boolean))];
  $("mem-cats").replaceChildren(
    ...cats.map((c) => {
      const b = button(c === "all" ? `All ${memories.length}` : c, { className: "chip", onClick: () => { category = c; drawMemories(); } });
      b.setAttribute("aria-pressed", String(category === c));
      return b;
    }),
  );
  const q = $("mem-search").value.trim().toLowerCase();
  const shown = memories.filter(
    (m) => (category === "all" || m.category === category) && (!q || `${m.title} ${m.category} ${m.memory_type}`.toLowerCase().includes(q)),
  );
  const list = $("mem-list");
  if (!shown.length) {
    list.replaceChildren(el("li", "empty", memories.length ? "No memory matches." : "No long-term memories yet."));
    return;
  }
  list.replaceChildren(
    ...shown.slice(0, 300).map((m) => {
      const li = el("li");
      const b = button("", { className: "item", onClick: () => openMemory(m.uuid) });
      b.append(el("span", "item-title", m.title), el("span", "item-meta", `${m.category} - ${m.memory_type} - ${fmtWhen(m.updated_at)}`));
      if (m.uuid === selected) b.setAttribute("aria-current", "true");
      li.append(b);
      return li;
    }),
  );
}

async function openMemory(uuid) {
  selected = uuid;
  drawMemories();
  const box = $("mem-detail");
  box.replaceChildren(el("p", "empty", "Loading..."));
  try {
    const m = await api(`/hud/memories/${encodeURIComponent(uuid)}`);
    const kv = el("dl", "kv");
    for (const [k, v] of [
      ["Category", m.category],
      ["Type", m.memory_type],
      ["Importance", m.importance],
      ["Confidence", m.confidence],
      ["Version", m.version],
      ["Source", m.source],
      ["Created", fmtWhen(m.created_at)],
      ["Updated", fmtWhen(m.updated_at)],
    ]) kv.append(el("dt", "", k), el("dd", "", v === null || v === undefined ? "-" : String(v)));
    const children = [el("p", "eyebrow", "Memory"), el("h2", "", m.title), el("pre", "", m.text || "(no text found in Vulcan's memory vault)"), el("h3", "", "Details"), kv];
    if (m.relationships && m.relationships.length) {
      children.push(el("h3", "", "Related"));
      const rel = el("ul", "perms");
      for (const r of m.relationships) rel.append(el("li", "perm neutral", `${r.relationship} ${r.target.slice(0, 8)}`));
      children.push(rel);
    }
    if (m.metadata && Object.keys(m.metadata).length) children.push(el("h3", "", "Metadata"), el("pre", "", JSON.stringify(m.metadata, null, 2)));
    box.replaceChildren(...children);
    box.querySelector("h2").style.cssText = "text-transform:none;letter-spacing:0;color:var(--text);font-size:1.05rem;margin-bottom:10px";
  } catch (e) {
    box.replaceChildren(el("p", "empty", `Couldn't load it: ${e.message}`));
  }
}

$("mem-search").addEventListener("input", drawMemories);
$("mem-refresh").addEventListener("click", loadMemories);

export function searchMemory(text = "") {
  $("mem-search").value = text;
  drawMemories();
  $("mem-search").focus();
}

// ---------- saved conversations (full-text search on the server) ----------

let convTimer = null;
let convSelected = null;

async function loadConversations() {
  if (!isOnline()) return;
  const q = $("conv-search").value.trim();
  try {
    const body = await api(`/hud/conversations${q ? `?q=${encodeURIComponent(q)}` : ""}`);
    drawConversations(body);
  } catch (e) {
    noteProblem("archive", e.message);
  }
}

function drawConversations(body) {
  const list = $("conv-list");
  const items = body.conversations || [];
  if (!items.length) {
    list.replaceChildren(el("li", "empty", $("conv-search").value ? "No saved chat matches." : "No saved chats yet."));
    return;
  }
  list.replaceChildren(
    ...items.map((c) => {
      const li = el("li");
      const b = button("", { className: "item", onClick: () => openConversation(c, body.current) });
      b.append(el("span", "item-title", c.first_message || "(empty)"));
      b.append(el("span", "item-meta", `${fmtWhen(c.created_at)} - ${c.turns} message${c.turns === 1 ? "" : "s"}${c.session_id === body.current ? " - current" : ""}`));
      if (c.session_id === convSelected) b.setAttribute("aria-current", "true");
      li.append(b);
      return li;
    }),
  );
}

async function openConversation(c, current) {
  convSelected = c.session_id;
  for (const b of $("conv-list").querySelectorAll(".item")) b.removeAttribute("aria-current");
  const box = $("conv-detail");
  box.replaceChildren(el("p", "empty", "Loading..."));
  try {
    const { turns } = await api(`/hud/conversations/${encodeURIComponent(c.session_id)}`);
    const log = el("div", "transcript");
    log.style.maxHeight = "70vh";
    for (const t of turns) {
      for (const [kind, who, text] of [["user", "YOU", t.user], ["vulcan", "VULCAN", t.assistant]]) {
        const line = el("article", `msg msg-${kind}`);
        const head = el("header", "who");
        head.append(el("span", "", who), el("time", "", fmtWhen(t.timestamp)));
        line.append(head, el("div", "body", text));
        log.append(line);
      }
    }
    box.replaceChildren(
      el("p", "eyebrow", c.session_id === current ? "Current conversation" : "Saved conversation (read-only)"),
      el("p", "muted small", `${fmtWhen(c.created_at)} to ${fmtWhen(c.updated_at)} - model ${c.active_model}`),
      log,
    );
  } catch (e) {
    box.replaceChildren(el("p", "empty", `Couldn't load it: ${e.message}`));
  }
}

$("conv-search").addEventListener("input", () => {
  clearTimeout(convTimer);
  convTimer = setTimeout(loadConversations, 250);
});
bus.on("conversations", () => {
  if (!$("conv-search").value) loadConversations();
});

// ---------- wiring ----------

bus.on("msg:status", drawOverview);
bus.on("reply_end", drawOverview);
bus.on("system", drawOverview);
bus.on("lifelog", drawErrors);
bus.on("view", ({ view, tab }) => {
  if (view !== "memory") return;
  if (tab === "long-term") loadMemories();
  if (tab === "conversations") loadConversations();
  if (tab === "diagnostics") loadLifeLog();
});
bus.on("link", ({ kind }) => {
  if (kind === "online") loadMemories();
});
drawOverview();
