// 10 Settings: presentation preferences (saved in this browser only) and, read-only, how Vulcan
// is configured. Nothing here changes a permission: the switches that do (skills, "Let Vulcan
// pick tools", the wake word) stay where they were, with the backend enforcing them. The one
// backend setting here is when the chat summary is made (chat_settings, saved with Vulcan).

import { $, bus, button, el, fillKv, prefs, store } from "../core.js";
import { newId, send } from "../link.js";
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
    for (const id of ["set-ai", "set-voice", "set-workspace", "set-about"]) fillKv($(id), [["Status", "loading (needs the link)"]]);
    return;
  }
  fillKv($("set-ai"), [
    ["Model", sys.model.name],
    ["Ollama", `${sys.model.ollama_url} (${s.ollama_online ? "online" : "offline"})`, s.ollama_online ? "ok" : "bad"],
    ["Temperature", sys.model.temperature],
    ["Thinking pass", sys.model.thinking_off ? "off (as Vulcan requires on CPU)" : "on"],
    ["Connect timeout", `${sys.model.timeout_seconds} s`],
    ["Reply timeout", `${sys.model.generation_timeout_seconds} s`],
    ["Calls per message", "one (chat); agents only in background workflows"],
  ]);
  fillKv($("set-voice"), [
    ["Speech to text", sys.voice.stt_model],
    ["Live text model", sys.voice.stt_partial_model || "off"],
    ["Language", sys.voice.stt_language],
    ["Piper voice", sys.voice.tts_voice],
    ["Wake engine", sys.voice.wake_engine],
    ["Wake word", sys.voice.wake_word],
    ["Wake threshold", sys.voice.wake_threshold],
  ]);
  fillKv($("set-workspace"), [
    ["Workspace folder", sys.workspace_dir],
    ["Memory database", s.db_bytes === undefined ? "-" : "SQLite in the workspace"],
    ["Knowledge vault", sys.knowledge_vault ? "connected (read-only)" : "off"],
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

fillKv($("set-keys"), SHORTCUTS);
drawVoicePrefs();
bus.on("msg:toolbox", drawVoicePrefs);
bus.on("prefs", ({ key }) => {
  applyPrefs();
  if (key !== "widgets") drawAppearance();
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
