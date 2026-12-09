// 08 Activity: the Life Log (GET /hud/life_log), the record of what Vulcan ran, refused,
// remembered and decided. Only backend events are listed; nothing from the browser is added.

import { $, api, bus, button, el, fmtDay, fmtWhen, noteProblem, store } from "../core.js";
import { isOnline } from "../link.js";

let entries = [];
let category = "all";
let selected = null;
let newestSeen = 0;

export function lifeLog() {
  return entries;
}

export async function loadLifeLog() {
  if (!isOnline()) return;
  try {
    entries = (await api("/hud/life_log?limit=500")).entries || [];
    newestSeen = entries.length ? entries[0].timestamp : 0;
    bus.emit("lifelog", entries);
    draw();
  } catch (e) {
    noteProblem("activity", e.message);
  }
}

function result() {
  return document.querySelector('input[name="act-result"]:checked').value;
}

function matches(e) {
  if (category !== "all" && e.subsystem !== category) return false;
  const r = result();
  if (r === "ok" && e.result !== "ok") return false;
  if (r === "bad" && e.result === "ok") return false;
  const q = $("act-search").value.trim().toLowerCase();
  return !q || `${e.action} ${e.summary} ${e.subsystem} ${e.result}`.toLowerCase().includes(q);
}

function draw() {
  const cats = ["all", ...[...new Set(entries.map((e) => e.subsystem))].sort()];
  $("act-cats").replaceChildren(
    ...cats.map((c) => {
      const n = c === "all" ? entries.length : entries.filter((e) => e.subsystem === c).length;
      const b = button(`${c === "all" ? "All" : c} ${n}`, { className: "chip", onClick: () => { category = c; draw(); } });
      b.setAttribute("aria-pressed", String(category === c));
      return b;
    }),
  );
  const shown = entries.filter(matches);
  const list = $("act-list");
  if (!shown.length) {
    list.replaceChildren(el("li", "empty", entries.length ? "Nothing matches." : isOnline() ? "The Life Log is empty." : "-"));
    return;
  }
  const items = [];
  let day = null;
  for (const e of shown) {
    const d = fmtDay(e.timestamp);
    if (d !== day) {
      day = d;
      items.push(el("li", "day", d));
    }
    const li = el("li");
    const b = button("", { className: `item tl-item${e.result === "ok" ? "" : " not-ok"}`, onClick: () => { selected = e.id; draw(); } });
    const time = el("time", "", fmtWhen(e.timestamp).split(", ").pop());
    const what = el("span");
    what.append(el("span", "item-title", e.action), el("span", "item-meta", e.summary));
    b.append(time, el("i"), what, el("span", `badge ${e.result === "ok" ? "" : "warn"}`, e.subsystem));
    if (e.id === selected) b.setAttribute("aria-current", "true");
    li.append(b);
    items.push(li);
  }
  list.replaceChildren(...items);
  drawDetail();
}

function drawDetail() {
  const box = $("act-detail");
  const e = entries.find((x) => x.id === selected);
  if (!e) {
    box.replaceChildren(el("p", "empty", "Select an event to inspect it."));
    return;
  }
  const kv = el("dl", "kv");
  for (const [k, v] of [
    ["When", new Date(e.timestamp * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "medium", hour12: true })],
    ["Area", e.subsystem],
    ["Result", e.result],
    ["Correlation", e.correlation_id || "-"],
  ]) kv.append(el("dt", "", k), el("dd", k === "Result" && v !== "ok" ? "tone-warn" : "", v));
  const children = [el("p", "eyebrow", "Life Log event"), el("h3", "", e.action), el("p", "", e.summary), kv];
  if (e.metadata && Object.keys(e.metadata).length) children.push(el("h3", "", "Details"), el("pre", "", JSON.stringify(e.metadata, null, 2)));
  box.replaceChildren(...children);
}

$("act-search").addEventListener("input", draw);
$("act-result").addEventListener("change", draw);
$("act-refresh").addEventListener("click", loadLifeLog);

// The status message carries the newest entries: reload the full list only when there's
// something new and the Activity view (or a module using it) is open.
let viewOpen = false;
bus.on("view", ({ view }) => {
  viewOpen = view === "activity";
  if (viewOpen) loadLifeLog();
});
bus.on("msg:status", (m) => {
  const newest = m.life_log && m.life_log.length ? m.life_log[0].timestamp : 0;
  if (newest > newestSeen && viewOpen) loadLifeLog();
});
bus.on("link", ({ kind }) => {
  if (kind === "online" && store.status === null) loadLifeLog();
});
