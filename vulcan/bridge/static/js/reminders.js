// Reminders, timers and the morning brief (vulcan/services/reminders.py). The bridge keeps them
// and decides when they go off; this shows them: a line in the chat, a card with Snooze and
// Dismiss, a chime, a notification and, when replies are read aloud, Vulcan says it.

import { bus, button, clockTime, el, store, toast } from "./core.js";
import { newId, send } from "./link.js";
import { notify } from "./notify.js";
import { addNotice } from "./views/assistant.js";

const SNOOZE_MINUTES = 10;

export function reminderAction(action, reminderId, minutes = null) {
  const message = { type: "reminder_action", id: newId("rem-"), action, reminder_id: reminderId };
  if (minutes !== null) message.minutes = minutes;
  if (!send(message)) toast("Not linked to Vulcan.", "warn");
}

// "in 4m 10s" / "in 2h 5m" / "tomorrow 9:00 AM"
export function untilText(due) {
  const secs = Math.max(0, Math.round(due - Date.now() / 1000));
  if (secs < 3600) return `in ${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, "0")}s`;
  if (secs < 12 * 3600) return `in ${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m`;
  const when = new Date(due * 1000);
  const sameDay = when.toDateString() === new Date().toDateString();
  return `${sameDay ? "" : `${when.toLocaleDateString(undefined, { weekday: "short" })} `}${clockTime(when)}`;
}

function say(text) {
  const voice = window.VulcanVoice;
  if (!voice) return;
  try {
    voice.playChime(0.8);
    voice.announce(text);
  } catch (e) {
    console.warn("Vulcan HUD: couldn't sound the reminder", e);
  }
}

// ---------- the card that stays until it's answered ----------

let box = null;

function alerts() {
  if (!box) {
    box = el("div", "reminder-alerts");
    box.setAttribute("role", "alert");
    document.body.append(box);
  }
  return box;
}

function showCard(m) {
  const label = m.kind === "timer" ? "TIMER DONE" : "REMINDER";
  const card = el("div", "reminder-card");
  const head = el("div", "reminder-head", m.missed ? `${label} - missed at ${clockTime(new Date(m.due * 1000))}` : label);
  const body = el("div", "reminder-text", m.text);
  const row = el("div", "row");
  row.append(
    button(`Snooze ${SNOOZE_MINUTES} min`, {
      onClick: () => {
        reminderAction("snooze", m.reminder_id, SNOOZE_MINUTES);
        card.remove();
      },
    }),
    button("Dismiss", { className: "primary", onClick: () => card.remove() }),
  );
  card.append(head, body, row);
  alerts().append(card);
}

// ---------- messages ----------

// A HUD (re)connecting is sent the list only when there's something in it.
bus.on("link", ({ kind }) => {
  if (kind !== "online" && store.reminders.length) {
    store.reminders = [];
    bus.emit("reminders", store.reminders);
  }
});

bus.on("msg:reminders", (m) => {
  store.reminders = m.reminders || [];
  bus.emit("reminders", store.reminders);
});

bus.on("msg:reminder", (m) => {
  const what = m.kind === "timer" ? `Timer done: ${m.text}` : `Reminder: ${m.text}`;
  addNotice(what, m.missed ? `went off at ${clockTime(new Date(m.due * 1000))} while the HUD was closed` : "");
  notify(what, "warn", null, { quiet: true });
  showCard(m);
  if (!m.missed) say(m.kind === "timer" ? `Your ${m.text} is done.` : `Reminder: ${m.text}.`);
});

bus.on("msg:brief", (m) => {
  addNotice(m.text, "morning brief");
  notify("Your morning brief is in the chat.", "ok", "#assistant");
  say(m.text);
});

bus.on("msg:reminder_result", (m) => toast(m.text));

// Timers count down in the Overview widget.
setInterval(() => {
  if (store.reminders.some((r) => r.due - Date.now() / 1000 < 3600)) bus.emit("reminders:tick");
}, 1000);
