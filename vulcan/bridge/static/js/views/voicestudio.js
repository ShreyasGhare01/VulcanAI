// 09 Voice Studio, plus the composer's Mic and Voice buttons and the Voice pill.
// Local speech (voice.js): the bridge turns speech into text with faster-whisper and reads
// replies aloud with Piper, both on this computer. The controls stay hidden until the server says
// it has them (pip install -e .[voice]).

import { $, bus, fillKv, fmtMs, noteProblem, prefs, store } from "../core.js";

const voice = window.VulcanVoice;
const v = store.voice;
const ui = {
  mic: $("mic"),
  speak: $("speak"),
  state: $("voice-state"),
  meter: $("mic-meter"),
  level: $("mic-level"),
  mark: $("mic-threshold"),
  wakeRow: $("wake-row"),
  wake: $("wake"),
  wakeLabel: $("wake-label"),
  partial: $("partial"),
  vsMic: $("vs-mic"),
  vsSpeak: $("vs-speak"),
  coreLevel: $("core"),
};
let transcribeStartedAt = null;
let info = null; // GET /voice/status

function changed() {
  bus.emit("voice", v);
  drawPill();
}

function drawPill() {
  const pill = $("pill-voice");
  const text = pill.querySelector("span");
  if (v.available === null) {
    pill.dataset.tone = "off";
    text.textContent = "-";
  } else if (!v.available.stt && !v.available.tts) {
    pill.dataset.tone = "off";
    text.textContent = "not installed";
  } else if (v.listen === "error") {
    pill.dataset.tone = "bad";
    text.textContent = "mic error";
  } else if (v.speaking) {
    pill.dataset.tone = "hot";
    text.textContent = "speaking";
  } else if (["listening", "hearing", "transcribing"].includes(v.listen)) {
    pill.dataset.tone = "hot";
    text.textContent = v.listen;
  } else if (v.listen === "waiting") {
    pill.dataset.tone = "ok";
    text.textContent = "wake word";
  } else {
    pill.dataset.tone = "ok";
    text.textContent = "ready";
  }
}

export function stopSpeaking() {
  voice.stopSpeaking();
}

export function setSpeakOn(on) {
  voice.setSpeakOn(on);
  v.speakOn = on;
  ui.speak.setAttribute("aria-pressed", String(on));
  ui.vsSpeak.textContent = `Read replies aloud: ${on ? "on" : "off"}`;
  ui.vsSpeak.setAttribute("aria-pressed", String(on));
  try {
    localStorage.setItem("vulcan.speak", on ? "1" : "0");
  } catch {
    // Storage may be blocked; the toggle still works for this page.
  }
  changed();
}

export function toggleMic() {
  if (!v.available || !v.available.stt) return false;
  if (voice.isListening()) voice.stopListening();
  else voice.startListening();
  return true;
}

// Replies are read aloud as they stream in (when Voice is on).
bus.on("token", (r) => r.silenced || voice.feed(r, r.text));
// A reply waiting for background work says so ("Reading chat history.").
bus.on("msg:reply_status", (m) => voice.announce(`${m.text}.`));
bus.on("reply_end", ({ r }) => r.silenced || voice.finish(r, r.text));
bus.on("before-send", () => voice.stopSpeaking());
bus.on("escape", () => {
  voice.stopSpeaking();
  voice.stopListening();
});

const MIC_TITLES = {
  off: "Talk to Vulcan hands-free. Your speech is turned into text on this computer.",
  blocked: "Click anywhere on the page to let the mic start.",
  waiting: "Waiting for the wake word. Click to mute the mic.",
  listening: "Listening. Just speak; click to stop.",
  hearing: "Hearing you...",
  transcribing: "Turning your speech into text...",
};

function voiceStateText(s) {
  switch (s) {
    case "off":
      return v.wakeOn ? "MIC MUTED" : "MIC OFF";
    case "blocked":
      return "CLICK TO START MIC";
    case "waiting":
      return `SAY "${v.wakePhrase.toUpperCase()}"`;
    case "listening":
      return "LISTENING";
    case "hearing":
      return "HEARING YOU";
    case "transcribing":
      return "TRANSCRIBING";
    default:
      return "MIC ERROR";
  }
}

voice.hooks.onListenState = (s) => {
  v.listen = s;
  ui.mic.dataset.state = s;
  const on = s !== "off" && s !== "error";
  ui.mic.classList.toggle("listening", on);
  ui.mic.setAttribute("aria-pressed", String(on));
  ui.mic.textContent = s === "off" && v.wakeOn ? "Muted" : "Mic";
  if (MIC_TITLES[s]) ui.mic.title = MIC_TITLES[s];
  ui.vsMic.textContent = on ? "Stop mic" : "Start mic";
  ui.state.dataset.state = s;
  ui.state.textContent = voiceStateText(s);
  if (s === "transcribing" && transcribeStartedAt === null) transcribeStartedAt = performance.now();
  if (s !== "transcribing" && s !== "hearing") transcribeStartedAt = null;
  if (!on) ui.coreLevel.style.setProperty("--level", "0");
  changed();
};

// The meter: the mic level on a log scale (speech is roughly 0.01-0.3 RMS), and a mark where
// the voice detector would count it as speech. Drawn at most once per frame; the same level
// drives the AI core's listening ring, so it moves only with real sound.
let pendingLevel = null;
const levelPct = (rms) => (rms <= 0 ? 0 : Math.max(0, Math.min(100, ((Math.log10(rms) + 3) / 2.7) * 100)));

voice.hooks.onLevel = (rms, threshold) => {
  const first = pendingLevel === null;
  pendingLevel = { rms, threshold };
  if (!first) return;
  requestAnimationFrame(() => {
    const { rms: level, threshold: mark } = pendingLevel;
    pendingLevel = null;
    const pct = Math.round(levelPct(level));
    ui.level.style.width = `${pct}%`;
    ui.meter.setAttribute("aria-valuenow", String(pct));
    ui.mark.hidden = !mark;
    ui.mark.style.left = `${levelPct(mark)}%`;
    ui.coreLevel.style.setProperty("--level", String(pct / 100));
  });
};

voice.hooks.onPartial = (text) => {
  ui.partial.textContent = text;
  ui.partial.hidden = !text;
};

voice.hooks.onTranscript = (text) => {
  if (transcribeStartedAt !== null) {
    $("t-stt").textContent = fmtMs(performance.now() - transcribeStartedAt);
    transcribeStartedAt = null;
  }
  $("vs-last").textContent = text;
  bus.emit("voice:transcript", text);
};

voice.hooks.onSpeakingChange = (speaking) => {
  v.speaking = speaking;
  ui.speak.classList.toggle("talking", speaking);
  $("vs-playing").textContent = speaking ? "speaking" : "idle";
  changed();
};

// The AI core pulses with Vulcan's voice: its loudness, frame by frame (views.css, --voice).
voice.hooks.onVoiceLevel = (level) => {
  ui.coreLevel.style.setProperty("--voice", level.toFixed(3));
};

voice.hooks.onIgnored = (reason) => {
  $("vs-last").textContent =
    reason === "vulcan" ? "(ignored: Vulcan's own voice)" : "(ignored: not your voice)";
};

voice.hooks.onMute = () => {
  $("vs-last").textContent = "(you asked Vulcan to turn the mic off)";
};

// The wake chime's switch and volume live in Settings > Voice, saved in this browser.
function applyChime() {
  voice.setChime(prefs.get("wakeChime"), prefs.get("wakeChimeVolume"));
}
applyChime();
voice.setSpeakEarly(prefs.get("speakEarly"));
bus.on("prefs", ({ key }) => {
  if (key === "wakeChime" || key === "wakeChimeVolume") applyChime();
  if (key === "speakEarly") voice.setSpeakEarly(prefs.get("speakEarly"));
});

voice.hooks.onSpeechLag = ({ ms, turnEnd }) => {
  const lag = $("t-voice-lag");
  lag.textContent = `${fmtMs(ms)}${turnEnd ? " (turn end)" : ""}`;
  lag.className = ms > 500 ? "tone-warn" : "";
};

voice.hooks.onError = (message) => {
  ui.mic.title = message;
  noteProblem("voice", message);
  console.warn(`Vulcan voice: ${message}`);
};

function showWake(on) {
  v.wakeOn = on;
  ui.wake.textContent = on ? "ON" : "OFF";
  ui.wake.setAttribute("aria-pressed", String(on));
  ui.wake.title = on
    ? `On: the mic stays open and Vulcan answers after "${v.wakePhrase}"`
    : "Off: use the Mic button to talk";
  voice.setWakeMode(on);
  drawInfo();
  changed();
}

async function setWake(on) {
  ui.wake.disabled = true;
  try {
    const res = await fetch("/voice/wake", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: on }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
    showWake(body.wake_enabled === true);
    // On: open the mic and wait for the word. Off: back to the Mic button.
    if (v.wakeOn) voice.startListening();
    else voice.stopListening();
  } catch (e) {
    voice.hooks.onError(`Wake word: ${e.message || e}`);
  } finally {
    ui.wake.disabled = false;
  }
}

function yes(b) {
  return b ? "installed" : "not installed";
}

function drawInfo() {
  const sys = store.system ? store.system.voice : null;
  fillKv($("vs-stt"), [
    ["Speech to text", info ? yes(info.stt) : "-", info && info.stt ? "ok" : "off"],
    ["Model", info ? info.stt_model : sys ? sys.stt_model : "-"],
    ["Live text", info ? (info.partials ? `on (${sys ? sys.stt_partial_model : "smaller model"})` : "off") : "-"],
    ["Language", sys ? sys.stt_language : "-"],
    ["Runs on", "this computer (CPU)"],
  ]);
  fillKv($("vs-tts"), [
    ["Voice output", info ? yes(info.tts) : "-", info && info.tts ? "ok" : "off"],
    ["Piper voice", info ? info.tts_voice : sys ? sys.tts_voice : "-"],
    ["Read replies aloud", v.speakOn ? "on" : "off"],
  ]);
  fillKv($("vs-wake-kv"), [
    ["Engine", sys ? sys.wake_engine : "-"],
    ["Word", info ? info.wake_phrase || "-" : "-"],
    ["Switched", v.wakeOn ? "on" : "off", v.wakeOn ? "ok" : ""],
    ...(sys && sys.wake_engine === "openwakeword" ? [["Threshold", sys.wake_threshold]] : []),
  ]);
}

bus.on("system", drawInfo);

// ---------- voice ID ----------

// Read one of these aloud for each sample: different sounds make a better voiceprint.
const ENROLL_LINES = [
  "Vulcan, what's on my calendar for tomorrow morning?",
  "The quick brown fox jumps over the lazy dog near the river bank.",
  "Remind me to call the bank at four thirty this afternoon.",
  "Open my notes from last week and read me the summary, please.",
  "I'd like a cup of coffee, a quiet room and two hours to think.",
];
const ENROLL_SECONDS = 5;

async function voiceCall(url, init = {}) {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
  return body;
}

function drawSpeaker() {
  if (!info) return;
  const lock = $("speaker-lock");
  const ready = (info.enrolled || 0) >= (info.enroll_ready || 3);
  lock.textContent = info.speaker_lock ? "ON" : "OFF";
  lock.setAttribute("aria-pressed", String(!!info.speaker_lock));
  lock.disabled = !info.speaker || (!info.speaker_lock && !ready);
  lock.title = ready || info.speaker_lock ? "" : `Record ${info.enroll_ready || 3} samples first`;
  $("enroll").disabled = !info.speaker || !info.stt;
  $("enroll-forget").disabled = !info.speaker || !info.enrolled;
  fillKv($("vs-speaker-kv"), [
    ["Voice ID", yes(info.speaker), info.speaker ? "ok" : "off"],
    ["Your voice", info.enrolled ? `${info.enrolled} sample${info.enrolled === 1 ? "" : "s"}` : "not recorded"],
    ["Only your voice", info.speaker_lock ? "on" : "off", info.speaker_lock ? "ok" : ""],
    ["Vulcan's own voice", info.speaker ? "ignored" : "-"],
  ]);
}

async function recordSample() {
  const button = $("enroll");
  const prompt = $("enroll-prompt");
  button.disabled = true;
  const line = ENROLL_LINES[(info.enrolled || 0) % ENROLL_LINES.length];
  prompt.hidden = false;
  prompt.textContent = `Recording for ${ENROLL_SECONDS} s. Read aloud: "${line}"`;
  try {
    const pcm = await voice.recordSample(ENROLL_SECONDS);
    if (!pcm.byteLength) throw new Error("the mic stopped");
    prompt.textContent = "Saving your voiceprint...";
    const body = await voiceCall("/voice/enroll", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: pcm,
    });
    info.enrolled = body.enrolled;
    const need = (info.enroll_ready || 3) - body.enrolled;
    prompt.textContent =
      need > 0
        ? `Saved. ${need} more sample${need === 1 ? "" : "s"} before "Only answer my voice" can go on.`
        : "Saved. More samples (in different rooms or moods) make it more reliable.";
  } catch (e) {
    prompt.textContent = `Couldn't record: ${e.message || e}`;
  } finally {
    drawSpeaker();
  }
}

async function setSpeakerLock(on) {
  const lock = $("speaker-lock");
  lock.disabled = true;
  try {
    const body = await voiceCall("/voice/speaker", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: on }),
    });
    info.speaker_lock = body.speaker_lock === true;
  } catch (e) {
    voice.hooks.onError(`Voice ID: ${e.message || e}`);
  } finally {
    drawSpeaker();
  }
}

async function forgetVoice() {
  try {
    const body = await voiceCall("/voice/enroll", { method: "DELETE" });
    info.enrolled = body.enrolled;
    info.speaker_lock = body.speaker_lock;
    $("enroll-prompt").hidden = true;
  } catch (e) {
    voice.hooks.onError(`Voice ID: ${e.message || e}`);
  } finally {
    drawSpeaker();
  }
}

$("enroll").addEventListener("click", recordSample);
$("enroll-forget").addEventListener("click", forgetVoice);
$("speaker-lock").addEventListener("click", () => setSpeakerLock(!info.speaker_lock));

voice.checkAvailable().then((has) => {
  info = has;
  v.available = { stt: !!has.stt, tts: !!has.tts, wake: !!has.wake };
  $("speaker-missing").hidden = !!has.speaker;
  $("voice-missing").hidden = !!(has.stt || has.tts);
  if (has.tts) {
    ui.speak.hidden = false;
    ui.vsSpeak.disabled = false;
    let saved = null;
    try {
      saved = localStorage.getItem("vulcan.speak");
    } catch {
      saved = null;
    }
    // Audio may only start after a click, so a saved "on" takes effect at the first click.
    setSpeakOn(saved === "1");
    const flip = () => setSpeakOn(!v.speakOn);
    ui.speak.addEventListener("click", flip);
    ui.vsSpeak.addEventListener("click", flip);
  }
  if (has.stt && navigator.mediaDevices && window.AudioWorkletNode) {
    ui.mic.hidden = false;
    ui.vsMic.disabled = false;
    ui.mic.addEventListener("click", toggleMic);
    ui.vsMic.addEventListener("click", toggleMic);
    if (has.wake) {
      const phrase = has.wake_phrase || "the wake word";
      v.wakePhrase = phrase.charAt(0).toUpperCase() + phrase.slice(1); // "vulcan" -> "Vulcan"
      ui.wakeLabel.textContent = `Wake word "${v.wakePhrase}"`;
      ui.wakeRow.hidden = false;
      $("wake-missing").hidden = true;
      ui.wake.addEventListener("click", () => setWake(!v.wakeOn));
      showWake(has.wake_enabled === true);
      if (v.wakeOn) voice.startListening();
    }
  }
  drawInfo();
  drawSpeaker();
  changed();
});
