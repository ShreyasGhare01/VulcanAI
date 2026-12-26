// Approvals: a consequential action waits on the server until the user answers. The server
// decides and enforces everything (timeout, denial when no HUD is connected); this only shows
// the request and sends the answer. Deny is the default: it has focus, Esc picks it, and no
// answer before the timer runs out means denied.
//
// The dialog appears over every module, and Capabilities > Approval center lists the same
// requests, so a request is never hidden behind the module it came from.

import { $, bus, el, store } from "./core.js";
import { isOnline, newId, send } from "./link.js";

const ui = {
  box: $("approval"),
  cap: $("approval-cap"),
  why: $("approval-why"),
  perms: $("approval-perms"),
  args: $("approval-args"),
  timer: $("approval-timer"),
  queue: $("approval-queue"),
  deny: $("approval-deny"),
  approve: $("approval-approve"),
};

// Approve stays disabled briefly after a request appears, so a click meant for something else
// can't approve it.
export const APPROVE_ARM_MS = 800;

const seenAt = new Map(); // request_id -> when it was first shown here
let tick = null;
let shown = null; // request_id in the dialog
export const answered = []; // this session's outcomes, newest first

function changed() {
  bus.emit("approvals", store.approvals);
}

bus.on("msg:approval_request", (request) => {
  if (store.approvals.some((r) => r.request_id === request.request_id)) return;
  seenAt.set(request.request_id, performance.now());
  store.approvals.push(request);
  showDialog();
  changed();
});

bus.on("msg:approval_resolved", (m) => {
  const request = store.approvals.find((r) => r.request_id === m.request_id);
  store.approvals = store.approvals.filter((r) => r.request_id !== m.request_id);
  if (request) {
    answered.unshift({ request, approved: m.approved, reason: m.reason, at: Date.now() });
    answered.length = Math.min(answered.length, 50);
    bus.emit("approval:resolved", { request, m });
  }
  showDialog();
  changed();
});

// The link dropped: the server denies what it can't ask about, and a reconnect resends what
// still waits.
bus.on("link", ({ kind }) => {
  if (kind === "online") return;
  store.approvals = [];
  showDialog();
  changed();
});

export function isArmed(requestId) {
  const at = seenAt.get(requestId);
  return at !== undefined && performance.now() - at >= APPROVE_ARM_MS;
}

export function answer(requestId, approved) {
  const request = store.approvals.find((r) => r.request_id === requestId);
  if (!request || !isOnline()) return false;
  if (approved && !isArmed(requestId)) return false;
  return send({ type: "approval_response", id: newId("a-"), request_id: requestId, approved });
}

// What the user is asked to approve. Text going to Claude is shown as it will read, not as JSON.
export function argumentsText(request) {
  const args = request.arguments || {};
  if (request.capability === "claude.ask") return `Sent to Claude, on your plan:\n\n${args.prompt}`;
  return Object.keys(args).length ? JSON.stringify(args, null, 2) : "(no arguments)";
}

export function secondsLeft(request) {
  return Math.max(0, Math.ceil(request.expires_at - Date.now() / 1000));
}

export function showDialog() {
  clearInterval(tick);
  const request = store.approvals[0];
  if (!request) {
    ui.box.hidden = true;
    shown = null;
    return;
  }
  ui.cap.textContent = request.capability;
  ui.why.hidden = request.chosen_by_model !== true;
  ui.perms.replaceChildren(...request.permissions.map((p) => el("li", "perm consequential", p)));
  ui.args.textContent = argumentsText(request);
  ui.queue.textContent = store.approvals.length > 1 ? `(1 of ${store.approvals.length})` : "";
  const countdown = () => {
    ui.timer.textContent = `Denied automatically in ${secondsLeft(request)}s`;
    bus.emit("approvals:tick");
  };
  countdown();
  tick = setInterval(countdown, 500);
  ui.box.hidden = false;
  if (shown !== request.request_id) {
    shown = request.request_id;
    ui.approve.disabled = true;
    const remaining = Math.max(0, APPROVE_ARM_MS - (performance.now() - seenAt.get(request.request_id)));
    setTimeout(() => {
      if (shown === request.request_id) ui.approve.disabled = false;
    }, remaining);
    ui.deny.focus();
  }
}

function answerShown(approved) {
  if (shown === null) return;
  if (approved && ui.approve.disabled) return;
  answer(shown, approved);
}

ui.deny.addEventListener("click", () => answerShown(false));
ui.approve.addEventListener("click", () => answerShown(true));

// Esc on the dialog denies, as before.
bus.on("escape", () => {
  if (!ui.box.hidden) answerShown(false);
});
