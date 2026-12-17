// Shared helpers, the event bus and the HUD's state. Everything here mirrors what the bridge
// sent; nothing in the browser decides what Vulcan may do.

export const $ = (id) => document.getElementById(id);

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function button(label, { className = "", title = "", onClick = null, disabled = false } = {}) {
  const b = el("button", className, label);
  b.type = "button";
  if (title) b.title = title;
  b.disabled = disabled;
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

// --- event bus ---

const listeners = new Map();

export const bus = {
  on(event, fn) {
    if (!listeners.has(event)) listeners.set(event, new Set());
    listeners.get(event).add(fn);
    return () => listeners.get(event).delete(fn);
  },
  emit(event, data) {
    for (const fn of listeners.get(event) || []) {
      try {
        fn(data);
      } catch (e) {
        console.error(`Vulcan HUD: a "${event}" handler failed`, e);
      }
    }
  },
};

// --- state: the latest of everything the bridge sent ---

export const store = {
  link: "connecting", // connecting | online | offline | locked
  linkText: "CONNECTING",
  status: null, // the last status message / GET /status
  skills: [],
  autoTools: false,
  workflows: [],
  reminders: [], // reminders and timers that haven't gone off, soonest first
  approvals: [], // waiting requests, oldest first
  chat: { waiting: [], current: null, replies: new Map(), lastMetrics: null, sent: 0, history: [] },
  voice: { available: null, listen: "off", speaking: false, wakeOn: false, wakePhrase: "", speakOn: false },
  lastError: null, // { at, message } of the latest failed reply
  problems: [], // things that went wrong this session (System Monitor > Diagnostics)
  system: null, // GET /hud/system
  startedAt: Date.now(),
};

export function noteProblem(source, message) {
  store.problems.unshift({ at: Date.now(), source, message: String(message) });
  store.problems.length = Math.min(store.problems.length, 100);
  bus.emit("problems", store.problems);
}

// --- presentation preferences (this browser only; never permissions) ---

const PREFS_KEY = "vulcan.prefs";
const prefDefaults = {
  accent: "forge",
  density: "comfortable",
  font: "m",
  motion: "auto", // auto follows the OS reduced-motion setting
  sidebar: "open",
  widgets: null, // [{ id, visible }] in order; null = defaults
  wakeChime: true, // a short chime when the wake word is heard
  wakeChimeVolume: 0.5, // 0..1
  speakEarly: false, // start speaking a reply after its first few words, not its first sentence
  clock: "12h", // 12h | 24h
};
let prefCache = null;

export const prefs = {
  get(key) {
    if (prefCache === null) {
      try {
        prefCache = { ...prefDefaults, ...JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") };
      } catch {
        prefCache = { ...prefDefaults };
      }
    }
    return prefCache[key];
  },
  set(key, value) {
    prefs.get(key);
    prefCache[key] = value;
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefCache));
    } catch {
      // Storage may be blocked; the choice still applies to this page.
    }
    bus.emit("prefs", { key, value });
  },
};

// --- HTTP (read-only endpoints; same cookie as the WebSocket) ---

export async function api(path) {
  const res = await fetch(path, { credentials: "same-origin", cache: "no-store" });
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json();
}

// Sends a change as JSON (the Settings module). Resolves to { ok, status, data }.
export async function apiSend(path, body) {
  const res = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data };
}

// --- formatting ---

export function pad(n) {
  return String(n).padStart(2, "0");
}

// 12-hour time with AM/PM, e.g. "9:05:07 PM" (or "9:05 PM" without seconds), or 24-hour time
// ("21:05") when that's chosen in Settings > Appearance.
export function clockTime(d, withSeconds = false) {
  if (prefs.get("clock") === "24h") {
    return `${pad(d.getHours())}:${pad(d.getMinutes())}${withSeconds ? `:${pad(d.getSeconds())}` : ""}`;
  }
  const h = d.getHours() % 12 || 12;
  const s = withSeconds ? `:${pad(d.getSeconds())}` : "";
  return `${h}:${pad(d.getMinutes())}${s} ${d.getHours() < 12 ? "AM" : "PM"}`;
}

// "9:05 PM" today, "Dec 8, 9:05 PM" before that. ts in Unix seconds.
export function fmtWhen(ts) {
  if (ts === null || ts === undefined) return "-";
  const d = new Date(ts * 1000);
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return clockTime(d);
  const date = d.toLocaleDateString([], { month: "short", day: "numeric" });
  return `${date}, ${clockTime(d)}`;
}

export function fmtDay(ts) {
  const d = new Date(ts * 1000);
  const today = new Date();
  const yesterday = new Date(Date.now() - 86400000);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
}

export function fmtMs(ms) {
  if (ms === null || ms === undefined) return "-";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

export function fmtBytes(n) {
  if (n === null || n === undefined) return "-";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(1)} GB`;
}

export function fmtDuration(secs) {
  secs = Math.max(0, Math.floor(secs));
  const h = Math.floor(secs / 3600);
  const mmss = `${pad(Math.floor(secs / 60) % 60)}:${pad(secs % 60)}`;
  return h ? `${h}:${mmss}` : mmss;
}

export function count(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

// --- clipboard ---

// The older copy command works inside a click without asking for clipboard permission; the
// Clipboard API is the fallback.
export function copyText(text, refocus = null) {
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
  if (refocus) refocus.focus();
  if (copied) return Promise.resolve();
  return navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject(new Error("no clipboard"));
}

// --- toasts ---

export function toast(text, tone = "") {
  const box = $("toasts");
  const t = el("div", `toast ${tone}`, text);
  box.append(t);
  setTimeout(() => t.remove(), 4500);
}

// Fills a <dl> from [label, value, tone?] rows.
export function fillKv(dl, rows) {
  dl.replaceChildren();
  for (const [label, value, tone] of rows) {
    const dd = el("dd", tone ? `tone-${tone}` : "", value === null || value === undefined ? "-" : String(value));
    dl.append(el("dt", "", label), dd);
  }
}

// A stat tile: label, big value, optional sub line and tone.
export function stat(label, value, sub = "", tone = "", small = false) {
  const box = el("div", "stat");
  box.append(el("div", "label", label));
  box.append(el("div", `value${small ? " small-val" : ""}${tone ? ` tone-${tone}` : ""}`, value === null || value === undefined ? "-" : String(value)));
  if (sub) box.append(el("div", "sub", sub));
  return box;
}
