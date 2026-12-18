// 10 Settings: presentation preferences (saved in this browser only) and Vulcan's own settings
// (GET/POST /hud/settings, saved in <workspace>/settings.json). The backend checks every value
// before saving it and again at each start; nothing here changes a permission (skills, "Let
// Vulcan pick tools" and approvals stay where they were, enforced by the backend). When the chat
// summary is made is sent over the WebSocket (chat_settings, saved in chat_settings.json).

import { $, api, apiSend, bus, button, el, fillKv, prefs, store, toast } from "../core.js";
import { newId, send } from "../link.js";
import { currentView, show } from "../nav.js";
import { DEFAULT_WIDGETS, WIDGETS, widgetOrder } from "./overview.js";

const ACCENTS = [
  ["forge", "Forge red", "#e0242f"],
  ["ember", "Ember", "#ff5a1f"],
  ["molten", "Molten gold", "#f0a12b"],
  ["crimson", "Crimson", "#c81e5a"],
];

export const SHORTCUTS = [
  ["Ctrl+K", "Command palette: go anywhere, run a command"],
  ["Alt+N", "New conversation (Ctrl+N is kept by the browser)"],
  ["Ctrl+/", "Focus the message box"],
  ["Ctrl+F", "Search settings (in Settings)"],
  ["Alt+1 ... Alt+0", "Go to module 1 to 10"],
  ["Esc", "Close a dialog, stop the voice, or deny the approval on screen"],
  ["Enter / Shift+Enter", "Send / new line in the message box"],
];

// Applies the preferences to the page.
export function applyPrefs() {
  const root = document.documentElement;
  root.dataset.accent = prefs.get("accent");
  root.dataset.density = prefs.get("density");
  root.dataset.font = prefs.get("font");
  const motion = prefs.get("motion");
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  root.dataset.motion = motion === "auto" ? (reduce ? "reduced" : "full") : motion;
}

function seg(name, value, options, onChange) {
  const box = el("div", "seg");
  box.setAttribute("role", "radiogroup");
  for (const [v, label] of options) {
    const l = el("label");
    const input = el("input");
    input.type = "radio";
    input.name = name;
    input.value = v;
    input.checked = v === value;
    input.addEventListener("change", () => onChange(v));
    l.append(input, el("span", "", label));
    box.append(l);
  }
  return box;
}

function setting(label, help, control) {
  const row = el("div", "setting");
  const t = el("div");
  t.append(el("div", "", label), el("div", "muted", help));
  row.append(t, control);
  return row;
}

function drawAppearance() {
  const sw = el("div", "swatches");
  for (const [id, label, color] of ACCENTS) {
    const b = button("", { className: "swatch", title: label, onClick: () => prefs.set("accent", id) });
    b.style.background = `radial-gradient(circle at 35% 35%, #fff3d6 0 8%, ${color} 45%, #0a0a0a 100%)`;
    b.setAttribute("aria-label", label);
    b.setAttribute("aria-pressed", String(prefs.get("accent") === id));
    sw.append(b);
  }
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("set-appearance").replaceChildren(
    el("h2", "", "Appearance"),
    setting("Accent", "Within Vulcan's forge colours.", sw),
    setting("Density", "Spacing between panels.", seg("density", prefs.get("density"), [["comfortable", "Comfortable"], ["compact", "Compact"]], (v) => prefs.set("density", v))),
    setting("Text size", "", seg("font", prefs.get("font"), [["s", "Small"], ["m", "Medium"], ["l", "Large"]], (v) => prefs.set("font", v))),
    setting("Animation", `Auto follows your system's reduced-motion setting (now: ${reduce ? "reduce" : "no preference"}). Reduced keeps state colours but stops rotation.`,
      seg("motion", prefs.get("motion"), [["auto", "Auto"], ["full", "Full"], ["reduced", "Reduced"], ["off", "Off"]], (v) => prefs.set("motion", v))),
    setting("Sidebar", "", seg("sidebar", prefs.get("sidebar"), [["open", "Expanded"], ["collapsed", "Collapsed"]], (v) => prefs.set("sidebar", v))),
    setting("Clock", "How times are shown across the HUD.", seg("clock", prefs.get("clock"), [["12h", "12-hour (9:05 PM)"], ["24h", "24-hour (21:05)"]], (v) => prefs.set("clock", v))),
  );
}

function drawVoicePrefs() {
  const volume = el("input");
  volume.type = "range";
  volume.min = "0";
  volume.max = "100";
  volume.step = "5";
  volume.value = String(Math.round(prefs.get("wakeChimeVolume") * 100));
  volume.setAttribute("aria-label", "Wake chime volume");
  volume.disabled = !prefs.get("wakeChime");
  // Saved (and played, to hear it) when let go, so dragging doesn't chime on every step.
  volume.addEventListener("change", () => {
    const v = Number(volume.value) / 100;
    prefs.set("wakeChimeVolume", v);
    if (window.VulcanVoice) window.VulcanVoice.playChime(v);
  });
  const onOff = seg("wake-chime", prefs.get("wakeChime") ? "on" : "off", [["on", "On"], ["off", "Off"]], (v) => {
    prefs.set("wakeChime", v === "on");
    volume.disabled = v !== "on";
  });
  const summary = seg(
    "summary-when-idle",
    store.summaryWhenIdle === false ? "now" : "pause",
    [["pause", "When I pause"], ["now", "Right after a reply"]],
    (v) => send({ type: "chat_settings", id: newId("chat-settings-"), summary_when_idle: v === "pause" }),
  );
  const early = seg("speak-early", prefs.get("speakEarly") ? "on" : "off", [["on", "On"], ["off", "Off"]], (v) =>
    prefs.set("speakEarly", v === "on"));
  $("set-voice-prefs").replaceChildren(
    el("h2", "", "Wake chime"),
    setting("Chime", "A short sound when Vulcan hears the wake word, so you know to start talking.", onOff),
    setting("Volume", "Saved in this browser. Let go of the slider to hear it.", volume),
    el("h2", "", "Speech"),
    setting(
      "Start speaking sooner",
      "Speak the first few words of a reply as soon as they arrive, instead of waiting for the first sentence. Quicker, but the first words can sound cut off.",
      early,
    ),
    el("h2", "", "Chat summary"),
    setting(
      "Make it",
      "Every 10 messages Vulcan writes a short summary of the chat, for after a restart (replies always see the chat itself). When I pause: it waits for a minute without messages, so it never holds a reply up. Right after a reply: it starts at once and stops when you send a message; that reply waits a few seconds and says \"Reading chat history\". Saved with Vulcan.",
      summary,
    ),
  );
}

function drawWidgets() {
  const list = $("set-widgets");
  const order = widgetOrder();
  const save = (next) => prefs.set("widgets", next);
  list.replaceChildren(
    ...order.map((w, i) => {
      const li = el("li", "widget-row");
      const show = button(w.visible ? "Shown" : "Hidden", {
        className: "switch",
        onClick: () => save(order.map((x) => (x.id === w.id ? { ...x, visible: !x.visible } : x))),
      });
      show.setAttribute("aria-pressed", String(w.visible));
      show.setAttribute("aria-label", `Show ${WIDGETS[w.id][0]}`);
      const move = (d) => {
        const next = order.slice();
        [next[i], next[i + d]] = [next[i + d], next[i]];
        save(next);
      };
      li.append(
        el("span", "", WIDGETS[w.id][0]),
        button("Up", { className: "small", disabled: i === 0, onClick: () => move(-1), title: "Move up" }),
        button("Down", { className: "small", disabled: i === order.length - 1, onClick: () => move(1), title: "Move down" }),
        show,
      );
      return li;
    }),
  );
  list.append(el("li", "widget-row", ""));
  list.lastChild.append(button("Reset to default", { className: "ghost small", onClick: () => save(DEFAULT_WIDGETS.map((id) => ({ id, visible: true }))) }));
}

function drawConfig() {
  const sys = store.system;
  const s = store.status || {};
  if (!sys) {
    for (const id of ["set-ai", "set-workspace", "set-about"]) fillKv($(id), [["Status", "loading (needs the link)"]]);
    return;
  }
  fillKv($("set-ai"), [
    ["Model in use", sys.model.name],
    ["Ollama", `${sys.model.ollama_url} (${s.ollama_online ? "online" : "offline"})`, s.ollama_online ? "ok" : "bad"],
    ["Thinking pass", sys.model.thinking_off ? "off (as Vulcan requires on CPU)" : "on"],
    ["Connect timeout", `${sys.model.timeout_seconds} s`],
    ["Calls per message", "one (chat); agents only in background workflows"],
  ]);
  fillKv($("set-workspace"), [
    ["Workspace folder", sys.workspace_dir],
    ["Memory database", s.db_bytes === undefined ? "-" : "SQLite in the workspace"],
    ["Main vault", sys.knowledge_vault ? "connected (read-only)" : "off"],
    ["Folder watching", sys.folder_watch ? `${sys.folder_watch} folder(s)` : "off"],
    ["Bridge", `127.0.0.1:${sys.bridge_port} (loopback only, signed-in browsers only)`],
  ]);
  fillKv($("set-about"), [
    ["Version", sys.version],
    ["Python", sys.python],
    ["Platform", sys.platform],
    ["HUD", "HTML, CSS and plain JavaScript modules served by the bridge"],
  ]);
}

// --- Vulcan's own settings (backend) ---

const GROUPS = {
  vaults: ["Obsidian vaults", "Vulcan reads your main vault and never writes to it. It writes only in its own personal vault. The two can never be the same folder, or one inside the other: the backend refuses that, and Vulcan won't start that way however it was set."],
  model: ["Model", "The local model Vulcan chats with, through Ollama on this computer."],
  voice: ["Voice", "Speech to text (faster-whisper) and Vulcan's voice (Piper), both on your CPU."],
  wake: ["Wake word", "How Vulcan hears its name."],
  safety: ["Safety", "Approvals stay on for every consequential action; only how long a pop-up waits can change."],
  folders: ["Folders", "Folders Vulcan may look at. It only lists files here; it never opens or changes them."],
  system: ["System", "Where and how Vulcan runs, how web searches are done, and your Home Assistant."],
};

let settings = null; // GET /hud/settings
let models = []; // installed Ollama models, for the model field's suggestions
const drafts = new Map(); // key -> value typed but not saved
const errors = new Map(); // key -> problem from the last check
const checkTimers = new Map();

function sourceText(s) {
  if (s.source === "hud") return s.env_set ? `Saved here (overrides ${s.env})` : "Saved here";
  if (s.source === "env") return `From ${s.env}`;
  return "Default";
}

function shown(value, kind) {
  if (kind === "paths") return (value || []).join("\n");
  return value === null || value === undefined ? "" : String(value);
}

function current(s) {
  return drafts.has(s.key) ? drafts.get(s.key) : shown(s.value, s.kind);
}

function control(s, onInput) {
  let input;
  if (s.kind === "choice") {
    input = el("select");
    for (const c of s.choices) {
      const o = el("option", "", c.label);
      o.value = c.value;
      input.append(o);
    }
    input.value = current(s);
    input.addEventListener("change", () => onInput(input.value));
  } else if (s.kind === "paths") {
    input = el("textarea");
    input.rows = 3;
    input.placeholder = "One folder per line";
    input.value = current(s);
    input.addEventListener("input", () => onInput(input.value));
  } else {
    input = el("input");
    input.type = s.kind === "int" || s.kind === "float" ? "number" : "text";
    if (s.min !== null) input.min = String(s.min);
    if (s.max !== null) input.max = String(s.max);
    if (s.kind === "float") input.step = s.max <= 2 ? "0.05" : "1";
    if (s.kind === "path") input.placeholder = s.optional ? "Empty = off" : "C:\\Users\\you\\Folder";
    if (s.kind === "file") input.placeholder = "Empty = none";
    input.spellcheck = false;
    input.value = current(s);
    if (s.key === "model.default_model" && models.length) {
      input.setAttribute("list", "set-models");
    }
    input.addEventListener("input", () => onInput(input.value));
  }
  input.setAttribute("aria-label", s.label);
  input.id = `set-${s.key.replace(".", "-")}`;
  return input;
}

function payloadValue(s, text) {
  if (s.kind === "paths") return text.split("\n").map((x) => x.trim()).filter(Boolean);
  if (s.kind === "int" || s.kind === "float") return text.trim() === "" ? text : Number(text);
  return text;
}

async function check(s, text) {
  const res = await apiSend("/hud/settings", { changes: { [s.key]: payloadValue(s, text) }, dry_run: true });
  if (!drafts.has(s.key) || drafts.get(s.key) !== text) return; // typed on since
  if (res.ok) errors.delete(s.key);
  else errors.set(s.key, (res.data && res.data.errors && res.data.errors[s.key]) || `Couldn't check (HTTP ${res.status}).`);
  drawGroup(s.group);
}

async function save(s, value) {
  const res = await apiSend("/hud/settings", { changes: { [s.key]: value } });
  if (!res.ok) {
    errors.set(s.key, (res.data && res.data.errors && res.data.errors[s.key]) || `Not saved (HTTP ${res.status}).`);
    drawGroup(s.group);
    return;
  }
  drafts.delete(s.key);
  errors.delete(s.key);
  settings = res.data;
  toast(value === null ? `${s.label}: back to ${s.env_set ? s.env : "the default"}` : `${s.label} saved${s.live ? "" : " (applies after a restart)"}`, "ok");
  drawSettings();
}

function settingRow(s) {
  const row = el("div", "setting setting-edit");
  row.dataset.key = s.key; // so a search for "web.browser" finds it too
  const text = el("div");
  const meta = el("div", "setting-meta");
  meta.append(el("span", "tag", sourceText(s)), el("span", `tag ${s.live ? "tag-live" : ""}`, s.live ? "Applies now" : "Applies after a restart"));
  if (s.pending) meta.append(el("span", "tag tag-warn", "Restart to apply"));
  text.append(el("label", "", s.label), el("div", "muted", s.help), meta);
  text.firstChild.htmlFor = `set-${s.key.replace(".", "-")}`;

  const side = el("div", "setting-control");
  const dirty = drafts.has(s.key) && drafts.get(s.key) !== shown(s.value, s.kind);
  const input = control(s, (v) => {
    drafts.set(s.key, v);
    clearTimeout(checkTimers.get(s.key));
    checkTimers.set(s.key, setTimeout(() => check(s, v), 450));
    saveBtn.disabled = true; // until the check below passes
  });
  const saveBtn = button("Save", { className: "small", disabled: !dirty || errors.has(s.key), onClick: () => save(s, payloadValue(s, current(s))) });
  const actions = el("div", "setting-actions");
  actions.append(saveBtn);
  if (dirty) actions.append(button("Undo", { className: "ghost small", onClick: () => { drafts.delete(s.key); errors.delete(s.key); drawGroup(s.group); } }));
  if (s.source === "hud") actions.append(button("Reset", { className: "ghost small", title: s.env_set ? `Back to ${s.env}` : "Back to the default", onClick: () => save(s, null) }));
  side.append(input, actions);
  const problem = errors.get(s.key) || (!drafts.has(s.key) && s.problem ? `Saved value skipped at start: ${s.problem}` : "");
  if (problem) side.append(el("div", "field-error", problem));
  if (s.pending && !drafts.has(s.key)) side.append(el("div", "muted small", `Running now: ${shown(s.running, s.kind).replace(/\n/g, ", ") || "(empty)"}`));
  row.append(text, side);
  return row;
}

function drawGroup(group) {
  const box = $(`set-g-${group}`);
  if (!box) return;
  const focused = document.activeElement && box.contains(document.activeElement) ? document.activeElement.id : null;
  const [title, intro] = GROUPS[group];
  box.replaceChildren(el("h2", "", title), el("p", "muted small", intro));
  if (!settings) {
    box.append(el("p", "muted", "Loading..."));
    return;
  }
  for (const s of settings.settings.filter((x) => x.group === group)) box.append(settingRow(s));
  if (focused && $(focused)) {
    const f = $(focused);
    f.focus();
    if (typeof f.value === "string" && f.setSelectionRange && f.type !== "number") f.setSelectionRange(f.value.length, f.value.length);
  }
}

function drawRestart() {
  const bar = $("set-restart");
  if (!settings || !settings.restart_pending) {
    bar.hidden = true;
    return;
  }
  const n = settings.settings.filter((s) => s.pending).length;
  bar.hidden = false;
  const msg = el("span", "", `${n === 1 ? "1 saved change applies" : `${n} saved changes apply`} when Vulcan restarts.`);
  bar.replaceChildren(msg);
  if (settings.restart_available) {
    bar.append(button("Restart Vulcan now", { className: "small", onClick: restartNow }));
  } else {
    bar.append(el("span", "muted small", "Restart it the way you started it."));
  }
}

async function restartNow() {
  const res = await apiSend("/hud/restart", {});
  if (!res.ok) {
    toast((res.data && res.data.error) || `Couldn't restart (HTTP ${res.status}).`, "bad");
    return;
  }
  toast("Restarting Vulcan with the saved settings...", "ok");
  const port = res.data.port;
  // Only on this computer: on the phone, tailscale serve keeps its own address.
  if (String(port) !== location.port && location.protocol === "http:") {
    // The HUD moves to the new port once Vulcan answers there (the sign-in cookie still works).
    const target = `${location.protocol}//${location.hostname}:${port}/`;
    const started = Date.now();
    const poll = async () => {
      try {
        await fetch(`${target}health`, { mode: "no-cors", cache: "no-store" });
        location.href = target;
      } catch {
        if (Date.now() - started < 120000) setTimeout(poll, 1500);
      }
    };
    setTimeout(poll, 2000);
  }
  // Same port: the link reconnects by itself, and loadSettings runs when it's back.
}

function drawStartup(state) {
  const box = $("set-startup");
  box.replaceChildren(el("h2", "", "Start with Windows"));
  if (!state || !state.supported) {
    box.append(el("p", "muted", "Only on Windows. Elsewhere, start Vulcan with python -m vulcan.server --background from your own startup scripts."));
    return;
  }
  const onOff = seg("startup", state.installed ? "on" : "off", [["on", "On"], ["off", "Off"]], async (v) => {
    const res = await apiSend("/hud/startup", { enabled: v === "on" });
    if (res.ok) {
      toast(v === "on" ? "Vulcan will start in the background when you sign in." : "Vulcan won't start with Windows.", "ok");
      drawStartup(res.data);
    } else {
      toast((res.data && res.data.error) || `Not changed (HTTP ${res.status}).`, "bad");
      drawStartup(state);
    }
  });
  box.append(setting("Start in the background at sign-in", "Puts Vulcan.cmd in your Startup folder (the same as python -m vulcan.startup install). Off removes it again. The tray icon opens the HUD.", onOff));
}

// --- Home Assistant (GET /hud/home, POST /hud/home/token, POST /hud/home/test) ---
// The token is pasted here and saved in its own file; the backend never sends it back.

let homeTest = null; // the last connection test's result

function drawHome(state) {
  const box = $("set-home");
  box.replaceChildren(
    el("h2", "", "Home Assistant"),
    el("p", "muted small", "Lights, plugs and LED strips through your own Home Assistant (the smarthome skill runs without asking; homesecurity asks before every lock or door). Set its address above, paste a long-lived access token here (Home Assistant: your profile, Security tab), then switch the skills on in Capabilities. See docs/home_assistant_setup.md."),
  );
  if (!state) {
    box.append(el("p", "muted", "Couldn't load the Home Assistant settings."));
    return;
  }
  const input = el("input");
  input.type = "password";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.id = "set-home-token";
  input.placeholder = state.token_set ? "Saved (paste a new one to replace it)" : "Paste the token";
  input.setAttribute("aria-label", "Home Assistant access token");
  const errorLine = el("div", "field-error");
  errorLine.hidden = true;
  const saveToken = async (token) => {
    const res = await apiSend("/hud/home/token", { token });
    if (!res.ok) {
      errorLine.textContent = (res.data && ((res.data.errors && res.data.errors.token) || res.data.error)) || `Not saved (HTTP ${res.status}).`;
      errorLine.hidden = false;
      return;
    }
    homeTest = null;
    toast(token === null ? "Home Assistant token removed." : "Home Assistant token saved.", "ok");
    drawHome(res.data);
  };
  const actions = el("div", "setting-actions");
  actions.append(button("Save", { className: "small", onClick: () => saveToken(input.value) }));
  if (state.token_source === "file") actions.append(button("Remove", { className: "ghost small", onClick: () => saveToken(null) }));
  const side = el("div", "setting-control");
  side.append(input, actions, errorLine);
  const text = el("div");
  const where = state.token_source === "env" ? "Set by VULCAN_HOME_TOKEN (that wins over one saved here)." : state.token_set ? "Saved on this computer, readable only by you." : "Not set.";
  text.append(el("label", "", "Access token"), el("div", "muted", `Sent only to the address above. ${where}`));
  text.firstChild.htmlFor = input.id;
  const row = el("div", "setting setting-edit");
  row.dataset.key = "home.token";
  row.append(text, side);
  box.append(row);

  const testRow = el("div", "setting");
  const result = el("div", "muted small");
  if (homeTest && !homeTest.ok) result.replaceChildren(el("span", "field-error", homeTest.error));
  if (homeTest && homeTest.ok) {
    const plain = homeTest.devices.filter((d) => !d.secure).length;
    const secure = homeTest.devices.length - plain;
    result.textContent = `Connected to ${homeTest.name} (Home Assistant ${homeTest.version}): ${plain} lights, plugs and fans${secure ? `, ${secure} locks or doors` : ""}${homeTest.areas.length ? `, areas ${homeTest.areas.join(", ")}` : ""}.`;
  }
  const testBtn = button("Test connection", {
    className: "small",
    disabled: !state.url || !state.token_set,
    onClick: async () => {
      testBtn.disabled = true;
      const res = await apiSend("/hud/home/test", {});
      homeTest = res.ok ? res.data : { ok: false, error: `Couldn't test (HTTP ${res.status}).` };
      drawHome(state);
    },
  });
  const t = el("div");
  t.append(el("div", "", "Test"), el("div", "muted", "Connects and counts the devices Vulcan can reach. Nothing is switched."), result);
  testRow.append(t, testBtn);
  box.append(testRow);
  if (homeTest && homeTest.ok && homeTest.devices.length) {
    const list = el("dl", "kv");
    fillKv(list, homeTest.devices.slice(0, 60).map((d) => [d.name, `${d.entity_id} (${d.state})${d.secure ? ", asks first" : ""}`]));
    box.append(list);
  }
}

async function loadHome() {
  try {
    drawHome(await api("/hud/home"));
  } catch {
    drawHome(null);
  }
}

// --- Phone access (GET /hud/phone): the sign-in link and QR code for tailscale serve ---

let phoneShown = false; // the QR code stays hidden until asked for: it signs a phone in

function drawPhone(state) {
  const box = $("set-phone");
  box.replaceChildren(
    el("h2", "", "Phone access"),
    el("p", "muted small", "Open the HUD on your phone over Tailscale (your own private network, free). Vulcan still listens on this computer only; tailscale serve passes your phone's requests to it, and approvals pop up on the phone too. Setup: MANUAL.md, Phone access."),
  );
  if (!state) {
    box.append(el("p", "muted", "Couldn't load the phone settings."));
    return;
  }
  if (!state.enabled) {
    box.append(el("p", "muted", "Off. Set \"Phone access (Tailscale name)\" above, then restart Vulcan."));
    return;
  }
  box.append(el("p", "", `Phone address: https://${state.host}/`));
  const reveal = button(phoneShown ? "Hide sign-in code" : "Show sign-in code", {
    className: "small",
    onClick: () => {
      phoneShown = !phoneShown;
      drawPhone(state);
    },
  });
  box.append(reveal);
  if (!phoneShown) return;
  box.append(el("p", "muted small", "Scan this with the phone's camera while Tailscale is on there. Anyone with this code or link can use Vulcan as you, so don't share it; to sign every device out, delete bridge_token in the workspace folder and restart Vulcan."));
  if (state.qr_svg) {
    const qr = el("div", "phone-qr");
    qr.innerHTML = state.qr_svg; // made by the bridge (segno) from the link below
    box.append(qr);
  }
  const link = el("input");
  link.readOnly = true;
  link.value = state.url;
  link.setAttribute("aria-label", "Phone sign-in link");
  link.addEventListener("focus", () => link.select());
  box.append(link);
}

async function loadPhone() {
  try {
    drawPhone(await api("/hud/phone"));
  } catch {
    drawPhone(null);
  }
}

function drawSettings() {
  for (const g of Object.keys(GROUPS)) drawGroup(g);
  drawRestart();
  loadHome(); // the Test button needs the address, which may just have been saved
  loadPhone();
  let list = $("set-models");
  if (!list) {
    list = el("datalist");
    list.id = "set-models";
    document.body.append(list);
  }
  list.replaceChildren(...models.map((m) => { const o = el("option"); o.value = m; return o; }));
}

async function loadSettings() {
  try {
    [settings, { models }] = await Promise.all([api("/hud/settings"), api("/hud/models")]);
  } catch (e) {
    for (const g of Object.keys(GROUPS)) {
      const box = $(`set-g-${g}`);
      if (box && !settings) box.replaceChildren(el("h2", "", GROUPS[g][0]), el("p", "muted", `Couldn't load the settings: ${e.message}`));
    }
    return;
  }
  drawSettings();
  try {
    drawStartup(await api("/hud/startup"));
  } catch {
    drawStartup(null);
  }
}

// --- search ---
// Typing in the search box shows the matching settings of every tab at once, each under its
// tab's name, and edits work right there. Every word typed must appear in the setting's name,
// help, current choices, its tab or its key. Clearing the search goes back to the tab you were on.

const view = document.querySelector('[data-view="settings"]');
const searchBox = $("set-search");
const tabLabels = new Map([...view.querySelectorAll(".tabs [data-tab]")].map((b) => [b.dataset.tab, b.textContent]));
for (const p of view.querySelectorAll(":scope > [data-panel]")) p.dataset.label = tabLabels.get(p.dataset.panel) || "";

function matches(words, text) {
  const t = text.toLowerCase();
  return words.every((w) => t.includes(w));
}

// Within a panel, a heading (and its intro) is hidden while none of the settings under it match.
function hideEmptyHeadings(box, searching) {
  let section = [];
  const close = () => {
    const visible = section.some((n) => (n.matches(".setting, .widget-row") || n.querySelector(".setting, .widget-row")) && !n.hidden);
    for (const n of section) if (!n.matches(".setting, .widget-row")) n.hidden = searching && !visible;
    section = [];
  };
  for (const node of box.children) {
    if (node.tagName === "H2" || node.tagName === "H3") close();
    section.push(node);
  }
  close();
}

function applySearch() {
  const words = searchBox.value.toLowerCase().split(/\s+/).filter(Boolean);
  const searching = words.length > 0;
  const panels = [...view.querySelectorAll(":scope > [data-panel]")];
  let found = 0;
  for (const panel of panels) {
    const tab = `${panel.dataset.label} ${panel.dataset.panel}`;
    let panelHits = 0;
    for (const box of panel.children) {
      const rows = [...box.querySelectorAll(".setting, .widget-row")];
      let hits = 0;
      if (rows.length) {
        for (const row of rows) {
          const hit = !searching || matches(words, `${row.textContent} ${row.dataset.key || ""} ${tab}`);
          row.hidden = !hit;
          if (hit) hits += 1;
        }
      } else {
        hits = !searching || matches(words, `${box.textContent} ${tab}`) ? 1 : 0;
      }
      box.hidden = searching && hits === 0;
      if (rows.length) hideEmptyHeadings(box, searching);
      panelHits += hits;
    }
    if (searching) panel.hidden = panelHits === 0;
    found += searching ? panelHits : 0;
  }
  view.classList.toggle("searching", searching);
  $("set-search-none").hidden = !searching || found > 0;
  const count = searching ? (found === 1 ? "1 match" : `${found} matches`) : "";
  const counter = $("set-search-count");
  if (counter.textContent !== count) counter.textContent = count;
}

function endSearch() {
  searchBox.value = "";
  applySearch();
  show("settings"); // back to the tab you were on
}

searchBox.addEventListener("input", () => {
  if (searchBox.value.trim()) applySearch();
  else endSearch();
});
searchBox.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && searchBox.value) {
    e.stopPropagation(); // Esc here only clears the search
    endSearch();
  }
});
// Picking a tab ends the search.
view.querySelector(".tabs").addEventListener("click", () => {
  if (view.classList.contains("searching")) endSearch();
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f" && currentView() === "settings") {
    e.preventDefault();
    searchBox.focus();
    searchBox.select();
  }
});
// Settings are drawn again when they load or are saved: keep the search applied to them.
// (Changes to the match count itself are left out, or this would run forever.)
const searchBar = searchBox.parentElement;
new MutationObserver((changes) => {
  if (searchBox.value.trim() && changes.some((c) => !searchBar.contains(c.target))) applySearch();
}).observe(view, { childList: true, subtree: true });

bus.on("link", ({ kind }) => {
  if (kind === "online") loadSettings();
});

fillKv($("set-keys"), SHORTCUTS);
drawVoicePrefs();
bus.on("msg:toolbox", drawVoicePrefs);
bus.on("prefs", ({ key }) => {
  applyPrefs();
  if (key !== "widgets") drawAppearance();
  if (key === "clock") drawConfig();
  drawWidgets();
});
bus.on("system", drawConfig);
bus.on("msg:status", drawConfig);
window.matchMedia("(prefers-reduced-motion: reduce)").addEventListener("change", () => {
  applyPrefs();
  drawAppearance();
});
applyPrefs();
drawAppearance();
drawWidgets();
drawConfig();
drawSettings();
loadSettings();
