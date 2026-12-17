// The stop key: the STOP button, Ctrl+Alt+S in this page, "Vulcan, stop", and the global key
// (python -m vulcan.stop, set up with `python -m vulcan.stop install`). This page stops
// speaking at once; the bridge ends the reply, denies actions waiting for approval and pauses
// running workflows, then tells every open HUD ("stopped"), which stops its voice too.

import { $, bus, store, toast } from "./core.js";
import { newId, send } from "./link.js";

const voice = window.VulcanVoice;

// The reply being made isn't read aloud any further (the words already on their way included).
function silence() {
  const r = store.chat.current === null ? null : store.chat.replies.get(store.chat.current);
  if (r) r.silenced = true;
  if (voice) voice.stopSpeaking();
}

function flash() {
  const b = $("stop-all");
  b.classList.add("flash");
  setTimeout(() => b.classList.remove("flash"), 400);
}

export function stopAll(source = "hud") {
  silence();
  flash();
  if (!send({ type: "stop", id: newId("stop-"), source })) toast("Stopped the voice. Not linked to Vulcan.", "warn");
}

$("stop-all").addEventListener("click", () => stopAll("button"));
if (voice) voice.hooks.onStop = () => stopAll("voice");

bus.on("msg:stopped", (m) => {
  silence(); // also when another tab or the global key pressed it
  flash();
  const did = [];
  if (m.reply_stopped) did.push("the reply");
  if (m.approvals_denied) did.push(`${m.approvals_denied} waiting approval${m.approvals_denied > 1 ? "s" : ""} (denied)`);
  if (m.workflows_paused) did.push(`${m.workflows_paused} workflow${m.workflows_paused > 1 ? "s" : ""} (paused; resume in Workflows)`);
  toast(did.length ? `Stopped ${did.join(", ")}.` : "Stopped.", "warn");
});
