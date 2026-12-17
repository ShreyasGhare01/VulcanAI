// Vulcan HUD local voice: microphone capture, voice-activity detection, barge-in and playback.
// Speech-to-text (faster-whisper) and text-to-speech (Piper) run in the bridge on this computer
// (POST /voice/transcribe and /voice/speak). The browser's own speech services are never used,
// because some of them send audio or text to the cloud.
//
// With the wake word on, the mic stays open and its audio streams to the bridge (/voice/wake, on
// this computer) to listen for the phrase. Nothing said before the phrase is turned into text.
//
// Voice ID (when the bridge has it): the bridge checks whose voice each utterance is before
// turning it into text, and drops Vulcan's own voice heard back through the speakers and, with
// "Only answer my voice" on, anyone but the enrolled user. Speech over Vulcan's voice only
// interrupts it once the bridge says it isn't Vulcan's own voice (or someone else's).
"use strict";

window.VulcanVoice = (() => {
  const TARGET_RATE = 16000; // what /voice/transcribe takes
  const FRAME_MS = 20;

  // Voice-activity detection. RMS levels are 0..1. The threshold follows the room's noise floor.
  const VAD = {
    minRms: 0.012, // never call anything quieter than this speech
    ratio: 3.0, // speech is this many times louder than the noise floor
    onsetMs: 100, // this much loud audio, net of quiet frames, starts an utterance
    hangoverMs: 800, // this much quiet in a row ends it
    preRollMs: 300, // audio kept from just before the onset, so the first syllable isn't cut
    minSpeechMs: 250, // shorter bursts (a click, a cough) are dropped
    maxUtteranceMs: 20000, // a longer one is cut off and sent
    // While Vulcan is talking, its own voice can leak into the mic despite echo cancellation:
    // only clearly louder, longer speech counts, and that interrupts it (barge-in).
    speakingMinRms: 0.04,
    speakingRatio: 6.0,
    speakingOnsetMs: 200,
  };

  // Live text while speaking: a rough transcript from a smaller model. Only while speech is
  // actually going on, one request at a time, so it's done by the time the pause that ends the
  // utterance (hangoverMs) is over and doesn't hold up the real transcript.
  const PARTIAL = {
    firstAfterMs: 700, // speech before the first one
    gapMs: 500, // after one returns, wait this long before the next
    stopAfterQuietMs: 200, // none started once the speaker has been quiet this long
  };

  const WAKE = {
    chunkMs: 80, // what the bridge's wake word engines work on
    windowMs: 8000, // after the phrase alone, how long to wait for the request
    earlyMs: 1500, // a phrase heard this soon before an utterance starts belongs to it
    // The "Vulcan" engine answers only after it has turned the start of the speech into text,
    // which can be after the utterance ended here: a dropped utterance is kept this long in case
    // the phrase turns out to have been in it.
    lateMs: 2500,
    backlogMs: 3000, // audio kept while the model loads, so a phrase said straight away counts
    retryMs: 3000,
  };

  // Barge-in with voice ID: speech over Vulcan is checked after this much of it.
  const BARGE = { checkMs: 900 };

  const hooks = {
    onTranscript: (_text) => {},
    onIgnored: (_reason) => {}, // "vulcan" (its own voice) or "not_you" (voice ID)
    // off | blocked (needs a click before audio can start) | waiting (for the wake word) |
    // listening | hearing | transcribing | error
    onListenState: (_state) => {},
    onLevel: (_rms, _threshold) => {}, // every 20 ms frame while the mic is open
    onPartial: (_text) => {}, // live text of the utterance so far ("" clears it)
    onWake: () => {},
    onSpeakingChange: (_speaking) => {},
    onVoiceLevel: (_level) => {}, // 0..1, once a frame while Vulcan's voice plays (0 when it stops)
    onMute: () => {}, // "Vulcan, mute" turned the mic off
    onStop: () => {}, // "Vulcan, stop": the HUD sends the stop key to the bridge
    onSpeechLag: (_lag) => {}, // { ms, turnEnd }: from text ready to its audio starting
    onError: (_message) => {},
  };

  let ctx = null;
  let available = { stt: false, tts: false, partials: false, wake: false, wake_phrase: "", speaker: false };

  function audioContext() {
    if (!ctx) ctx = new AudioContext();
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }

  async function checkAvailable() {
    try {
      const res = await fetch("/voice/status", { credentials: "same-origin" });
      if (res.ok) available = await res.json();
    } catch {
      // Offline or an older server: no voice.
    }
    return available;
  }

  // ---------- speaking ----------

  const speaker = {
    on: false,
    early: false, // start a reply's speech after its first few words (setSpeakEarly)
    generation: 0, // bumped by stop(): audio still on its way for an older one is dropped
    queue: [], // promises of AudioBuffers, in reading order
    playing: null, // the AudioBufferSourceNode playing now
    pumping: false,
    offsets: new WeakMap(), // reply -> how much of its text has been queued
    recent: [], // { text, at } spoken lately, to spot Vulcan hearing itself
    started: new WeakSet(), // replies that have had a chunk queued
    lags: [], // the last few speech lags, for the HUD and for measuring
  };

  function isSpeaking() {
    return speaker.playing !== null || speaker.queue.length > 0;
  }

  function setSpeaking() {
    hooks.onSpeakingChange(isSpeaking());
  }

  // Markdown and code read badly aloud.
  function speakable(text) {
    return text
      .replace(/```[\s\S]*?(```|$)/g, " (code) ")
      .replace(/`([^`]*)`/g, "$1")
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S+/g, "a link")
      .replace(/[*_#>|~]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  // Where the last complete sentence in text ends (0 if none yet). Long run-ons are split at a
  // comma so speech can start before the model finishes them. A reply's first chunk may also
  // end at its first clause (first = true): the model writes a few words a second on this CPU,
  // so waiting for a whole first sentence would hold the voice back by seconds.
  // early (Settings > Voice > "Start speaking sooner", off by default): a reply's first chunk
  // ends after its first few words, so speech starts while the model is still on its first
  // sentence. The rest of that sentence is spoken next, as usual.
  const EARLY_WORDS = 5;
  function sentenceEnd(text, first = false, early = false) {
    let end = 0;
    const re = /[.!?…]+["')\]]*(?=\s)|\n+/g;
    let m;
    while ((m = re.exec(text)) !== null) end = m.index + m[0].length;
    if (end === 0 && first && early) {
      const words = new RegExp(`^\\s*(\\S+\\s+){${EARLY_WORDS}}`).exec(text);
      if (words) return words[0].length;
    }
    if (end === 0 && first) {
      const clause = /[,;:](?=\s)/g;
      while ((m = clause.exec(text)) !== null) {
        if (m.index >= 30) return m.index + 1;
      }
    }
    if (end === 0 && text.length > 180) {
      const comma = text.lastIndexOf(", ", 180);
      if (comma > 40) end = comma + 1;
    }
    return end;
  }

  function say(raw, turnEnd = false) {
    const text = speakable(raw);
    if (!text || !/[\p{L}\p{N}]/u.test(text)) return;
    const gen = speaker.generation;
    // Lag only means something when nothing is playing or waiting: otherwise this chunk is
    // just in line behind speech that is already going.
    const lag = isSpeaking() ? null : { from: performance.now(), turnEnd };
    speaker.recent.push({ text, at: Date.now() });
    const audio = fetch("/voice/speak", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    })
      .then(async (res) => {
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body.error || `speech failed (HTTP ${res.status})`);
        }
        return res.arrayBuffer();
      })
      .then((bytes) => audioContext().decodeAudioData(bytes))
      .catch((e) => {
        if (gen === speaker.generation) hooks.onError(String(e.message || e));
        return null;
      });
    speaker.queue.push({ gen, audio, lag });
    setSpeaking();
    pump();
  }

  function noteLag(lag) {
    const entry = { ms: Math.round(performance.now() - lag.from), turnEnd: lag.turnEnd };
    speaker.lags.push(entry);
    if (speaker.lags.length > 20) speaker.lags.shift();
    hooks.onSpeechLag(entry);
  }

  // How loud Vulcan's voice is right now, for the AI core to pulse with it.
  let analyser = null;
  function voiceAnalyser() {
    if (!analyser) {
      analyser = audioContext().createAnalyser();
      analyser.fftSize = 1024;
      analyser.connect(audioContext().destination);
    }
    return analyser;
  }

  let levelLoop = 0;
  function trackVoiceLevel() {
    if (levelLoop) return;
    const data = new Float32Array(1024);
    const step = () => {
      if (!speaker.playing) {
        levelLoop = 0;
        hooks.onVoiceLevel(0);
        return;
      }
      analyser.getFloatTimeDomainData(data);
      let sum = 0;
      for (const x of data) sum += x * x;
      // Speech is roughly 0.02-0.3 RMS: a log scale makes quiet syllables still move the core.
      const rms = Math.sqrt(sum / data.length);
      hooks.onVoiceLevel(rms <= 0 ? 0 : Math.max(0, Math.min(1, (Math.log10(rms) + 2.2) / 1.7)));
      levelLoop = requestAnimationFrame(step);
    };
    levelLoop = requestAnimationFrame(step);
  }

  async function pump() {
    if (speaker.pumping) return;
    speaker.pumping = true;
    try {
      while (speaker.queue.length) {
        const { gen, audio, lag } = speaker.queue[0];
        const buffer = await audio;
        if (gen !== speaker.generation) continue; // stop() already cleared the queue
        speaker.queue.shift();
        if (!buffer) continue;
        await new Promise((resolve) => {
          const src = audioContext().createBufferSource();
          src.buffer = buffer;
          src.connect(voiceAnalyser());
          src.onended = resolve;
          speaker.playing = src;
          setSpeaking();
          src.start();
          trackVoiceLevel();
          if (lag) noteLag(lag);
        });
        speaker.playing = null;
        setSpeaking();
      }
    } finally {
      speaker.pumping = false;
      setSpeaking();
    }
  }

  // Called with a reply's text so far, as tokens arrive: speaks each sentence once complete.
  function feed(reply, text) {
    if (!speaker.on || !available.tts) return;
    const from = speaker.offsets.get(reply) || 0;
    const end = sentenceEnd(text.slice(from), !speaker.started.has(reply), speaker.early);
    if (end === 0) return;
    speaker.offsets.set(reply, from + end);
    speaker.started.add(reply);
    say(text.slice(from, from + end));
  }

  // The reply is complete: speak whatever is left.
  function finish(reply, text) {
    if (!speaker.on || !available.tts) return;
    const from = speaker.offsets.get(reply) || 0;
    speaker.offsets.set(reply, text.length);
    speaker.started.add(reply);
    say(text.slice(from), true);
  }

  function stopSpeaking() {
    speaker.generation += 1;
    speaker.queue = [];
    if (speaker.playing) {
      try {
        speaker.playing.stop();
      } catch {
        // Already ended.
      }
    }
    setSpeaking();
  }

  function setSpeakOn(on) {
    speaker.on = on && available.tts;
    if (speaker.on) audioContext(); // a click is the user gesture that lets audio play
    else stopSpeaking();
  }

  // ---------- wake chime ----------

  // A short rising two-note chime when the wake word is heard, so you know to start talking.
  // Made here with oscillators: no audio file. Short and soft enough that the voice detector
  // doesn't take it for speech (it's under VAD.minSpeechMs, and echo cancellation removes it).
  const chime = { on: true, volume: 0.5 };

  function playChime(volume = chime.volume) {
    if (volume <= 0) return;
    const ac = audioContext();
    if (ac.state !== "running") return;
    const t0 = ac.currentTime;
    for (const [freq, at] of [[880, 0], [1320, 0.08]]) {
      const osc = ac.createOscillator();
      const gain = ac.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0, t0 + at);
      gain.gain.linearRampToValueAtTime(0.25 * volume, t0 + at + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.12);
      osc.connect(gain).connect(ac.destination);
      osc.start(t0 + at);
      osc.stop(t0 + at + 0.13);
    }
  }

  function setChime(on, volume) {
    chime.on = Boolean(on);
    chime.volume = Math.max(0, Math.min(1, Number(volume) || 0));
  }

  // "Vulcan, mute" / "Vulcan, turn off the mic": said to Vulcan, these switch the mic off
  // instead of going to the model.
  const MUTE = /^(?:please\s+)?(?:mute|mute (?:the )?mic(?:rophone)?|turn off (?:the |your )?mic(?:rophone)?|turn (?:the |your )?mic(?:rophone)? off)(?:\s+please)?$/i;

  function isMuteCommand(text) {
    return MUTE.test(text.replace(/[^\p{L}\p{N}' ]+/gu, " ").replace(/\s+/g, " ").trim());
  }

  // "Vulcan, stop" / "Vulcan, cancel that": the stop key by voice (the reply, Vulcan's voice,
  // waiting approvals and running workflows). Also only when said to Vulcan.
  const STOP = /^(?:please\s+)?(?:stop|stop (?:it|that|talking|everything|now)|cancel|cancel (?:it|that)|abort|be quiet|quiet|enough|shut up|never ?mind)(?:\s+please)?$/i;

  function isStopCommand(text) {
    return STOP.test(text.replace(/[^\p{L}\p{N}' ]+/gu, " ").replace(/\s+/g, " ").trim());
  }

  // ---------- listening ----------

  const mic = {
    stream: null,
    node: null,
    sink: null,
    state: "off",
    rate: 48000,
    frameLen: 960,
    pending: new Float32Array(0),
    floor: 0.003,
    loud: 0, // loud frames lately (a quiet one takes one back)
    quiet: 0, // consecutive quiet frames while in an utterance
    inUtterance: false,
    utterance: 0, // bumped at each onset, so late live text for an old one is dropped
    startedWhileSpeaking: false,
    preRoll: [], // last few frames before an onset
    frames: [], // the utterance being recorded
    voicedFrames: 0,
    busy: 0, // transcriptions in flight
    partialBusy: false,
    partialAt: 0, // when the last live-text request returned
    tapLoaded: false,
    bargePending: false, // speech over Vulcan waiting for the voice ID check
    recording: null, // { frames, need, done }: a voice ID sample being recorded
  };

  // The wake word: mic audio streams to the bridge, which answers when it hears the phrase.
  const wake = {
    on: false,
    ws: null,
    ready: false,
    retry: null,
    chunk: [], // frames waiting to make up the next 80 ms
    backlog: [], // chunks recorded while the server loads the model, sent once it's ready
    heardAt: -Infinity, // when the phrase was last heard (performance.now())
    windowUntil: 0, // listening for a request without the phrase until then
    utteranceAwake: false, // the current utterance began inside the window
    utteranceWoke: false, // the phrase was heard during the current utterance
    held: null, // { frames, whileSpeaking, at }: the last utterance dropped for want of the phrase
  };

  function setListenState(s) {
    mic.state = s;
    hooks.onListenState(s);
  }

  // Whether speech now would be turned into text.
  function awake() {
    return !wake.on || performance.now() < wake.windowUntil;
  }

  function idleState() {
    if (!mic.stream) return mic.busy ? "transcribing" : "off";
    if (ctx && ctx.state !== "running") return "blocked";
    if (mic.inUtterance && (awake() || wake.utteranceWoke)) return "hearing";
    if (mic.busy) return "transcribing";
    return awake() ? "listening" : "waiting";
  }

  const ms = (n) => Math.max(1, Math.round(n / FRAME_MS));

  function onSamples(chunk) {
    // Cut the stream into fixed frames.
    const joined = new Float32Array(mic.pending.length + chunk.length);
    joined.set(mic.pending);
    joined.set(chunk, mic.pending.length);
    let at = 0;
    while (joined.length - at >= mic.frameLen) {
      onFrame(joined.slice(at, at + mic.frameLen));
      at += mic.frameLen;
    }
    mic.pending = joined.slice(at);
  }

  function onFrame(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    const rms = Math.sqrt(sum / frame.length);
    const talking = isSpeaking();
    const threshold = talking
      ? Math.max(VAD.speakingMinRms, mic.floor * VAD.speakingRatio)
      : Math.max(VAD.minRms, mic.floor * VAD.ratio);
    hooks.onLevel(rms, threshold);
    if (mic.recording) {
      recordFrame(frame);
      return;
    }
    if (wake.on) wakeFrame(frame);

    if (!mic.inUtterance) {
      // Track the noise floor only between utterances: fall fast, rise slowly.
      mic.floor = rms < mic.floor ? mic.floor * 0.9 + rms * 0.1 : mic.floor * 0.995 + rms * 0.005;
      mic.preRoll.push(frame);
      if (mic.preRoll.length > ms(VAD.preRollMs)) mic.preRoll.shift();
      // Speech dips between syllables, so a quiet frame takes one back instead of resetting.
      mic.loud = rms > threshold ? mic.loud + 1 : Math.max(0, mic.loud - 1);
      if (mic.loud >= ms(talking ? VAD.speakingOnsetMs : VAD.onsetMs)) {
        mic.inUtterance = true;
        mic.utterance += 1;
        mic.startedWhileSpeaking = talking;
        mic.frames = mic.preRoll;
        mic.preRoll = [];
        mic.voicedFrames = mic.loud;
        mic.quiet = 0;
        wake.utteranceAwake = awake();
        wake.utteranceWoke = performance.now() - wake.heardAt < WAKE.earlyMs;
        // Barge-in: the user is talking over Vulcan. With the wake word on, only the phrase
        // (or talking inside the window after it) interrupts. With voice ID, only once the
        // bridge says it isn't Vulcan's own voice coming back (see checkBargeIn).
        mic.bargePending = false;
        if (talking && (wake.utteranceAwake || wake.utteranceWoke)) {
          if (available.speaker) mic.bargePending = true;
          else stopSpeaking();
        }
        setListenState(idleState());
      }
      return;
    }

    mic.frames.push(frame);
    // A little below the onset threshold to stay in, so trailing soft syllables are kept.
    if (rms > threshold * 0.7) {
      mic.voicedFrames += 1;
      mic.quiet = 0;
    } else {
      mic.quiet += 1;
    }
    maybePartial();
    if (mic.bargePending && mic.frames.length >= ms(BARGE.checkMs)) checkBargeIn();
    const tooLong = mic.frames.length >= ms(VAD.maxUtteranceMs);
    if (mic.quiet >= ms(VAD.hangoverMs) || tooLong) endUtterance();
  }

  function endUtterance() {
    const frames = mic.frames;
    const voiced = mic.voicedFrames;
    const whileSpeaking = mic.startedWhileSpeaking;
    const woke = wake.utteranceWoke;
    const wanted = !wake.on || wake.utteranceAwake || woke;
    const addressed = woke || (wake.on && wake.utteranceAwake); // said after the wake word
    mic.inUtterance = false;
    mic.frames = [];
    mic.loud = 0;
    mic.quiet = 0;
    mic.bargePending = false;
    wake.utteranceAwake = false;
    wake.utteranceWoke = false;
    hooks.onPartial("");
    // With the wake word on, speech without the phrase is dropped here, never transcribed
    // (unless the phrase is heard in it within WAKE.lateMs: see onWakeWord).
    if (!wanted || voiced < ms(VAD.minSpeechMs)) {
      wake.held =
        !wanted && voiced >= ms(VAD.minSpeechMs)
          ? { frames, whileSpeaking, at: performance.now() }
          : null;
      setListenState(idleState());
      return;
    }
    wake.held = null;
    transcribe(toPcm16(frames), whileSpeaking, woke, addressed);
  }

  // Speech started while Vulcan was talking: interrupt it only if the bridge says this is not
  // Vulcan's own voice heard back (nor, with "Only answer my voice", someone else).
  function checkBargeIn() {
    mic.bargePending = false;
    const gen = speaker.generation;
    fetch("/voice/verify", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream" },
      body: toPcm16(mic.frames),
    })
      .then((res) => (res.ok ? res.json() : { accepted: true }))
      .catch(() => ({ accepted: true }))
      .then((body) => {
        if (body.accepted !== false && gen === speaker.generation) stopSpeaking();
      });
  }

  // ---------- voice ID samples ----------

  function recordFrame(frame) {
    const r = mic.recording;
    r.frames.push(frame);
    if (r.frames.length >= r.need) {
      mic.recording = null;
      r.done(toPcm16(r.frames));
    }
  }

  // Records seconds of mic audio for voice ID enrollment and returns it as 16 kHz PCM. The mic
  // is opened for it if it was off (and closed again after); nothing heard meanwhile is sent
  // anywhere else.
  async function recordSample(seconds) {
    const opened = !mic.stream;
    if (opened) await startListening();
    if (!mic.stream) throw new Error("The mic couldn't be opened.");
    if (ctx && ctx.state !== "running") await ctx.resume();
    mic.inUtterance = false;
    mic.frames = [];
    hooks.onPartial("");
    try {
      return await new Promise((resolve) => {
        mic.recording = { frames: [], need: ms(seconds * 1000), done: resolve };
      });
    } finally {
      mic.recording = null;
      if (opened) stopListening();
    }
  }

  // Live text: the utterance so far, while it's still going.
  function maybePartial() {
    if (!available.partials || mic.partialBusy) return;
    if (wake.on && !wake.utteranceAwake && !wake.utteranceWoke) return;
    if (mic.voicedFrames < ms(PARTIAL.firstAfterMs)) return;
    if (mic.quiet >= ms(PARTIAL.stopAfterQuietMs)) return;
    if (performance.now() - mic.partialAt < PARTIAL.gapMs) return;
    const utterance = mic.utterance;
    const woke = wake.utteranceWoke;
    mic.partialBusy = true;
    fetch("/voice/transcribe?partial=1", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream" },
      body: toPcm16(mic.frames),
    })
      .then((res) => (res.ok ? res.json() : {}))
      .then((body) => {
        if (typeof body.text !== "string") return; // the previous one was still running
        if (mic.inUtterance && mic.utterance === utterance) {
          hooks.onPartial(woke ? afterWakePhrase(body.text) : body.text);
        }
      })
      .catch(() => {})
      .finally(() => {
        mic.partialBusy = false;
        mic.partialAt = performance.now();
      });
  }

  // Concatenates the frames, resamples to 16 kHz (averaging each output sample's span, which
  // also filters out what 16 kHz can't hold) and packs 16-bit little-endian PCM.
  function toPcm16(frames) {
    const total = frames.reduce((n, f) => n + f.length, 0);
    const all = new Float32Array(total);
    let at = 0;
    for (const f of frames) {
      all.set(f, at);
      at += f.length;
    }
    const step = mic.rate / TARGET_RATE;
    const outLen = Math.floor(total / step);
    const out = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const a = Math.floor(i * step);
      const b = Math.max(a + 1, Math.floor((i + 1) * step));
      let s = 0;
      for (let j = a; j < b; j++) s += all[j];
      const v = Math.max(-1, Math.min(1, s / (b - a)));
      out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    return out.buffer; // Int16Array is little-endian on every platform a browser runs on
  }

  const words = (t) => t.toLowerCase().match(/[\p{L}\p{N}']+/gu) || [];

  // True when a transcript is mostly words Vulcan just said: its own voice came back in.
  function isEcho(text) {
    const cutoff = Date.now() - 30000;
    speaker.recent = speaker.recent.filter((r) => r.at >= cutoff);
    const said = new Set(speaker.recent.flatMap((r) => words(r.text)));
    const heard = words(text);
    if (!heard.length || !said.size) return false;
    const echoed = heard.filter((w) => said.has(w)).length;
    return echoed / heard.length >= 0.7;
  }

  // Edit distance, for names Whisper spells its own way ("Vulkan", "Volcano").
  function editDistance(a, b) {
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const row = [i];
      for (let j = 1; j <= b.length; j++) {
        row[j] = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      }
      prev = row;
    }
    return prev[b.length];
  }

  // The request after the wake phrase: "Hey, Jarvis. What time is it?" -> "What time is it?"
  // Whisper may mishear the name, so a transcript starting with the phrase's first word ("hey")
  // loses as many words as the phrase has. A one-word phrase ("vulcan") is also found, misspelt
  // by up to two letters, among the first three words: "Hey Vulkan, what's the time?".
  function afterWakePhrase(text, phrase = available.wake_phrase) {
    const parts = words(phrase || "");
    if (!parts.length) return text.trim();
    const sep = "[^\\p{L}\\p{N}']+";
    const exact = new RegExp(`(^|${sep})${parts.join(sep)}(${sep}|$)`, "iu");
    const m = exact.exec(text);
    if (m) return text.slice(m.index + m[0].length).trim();
    const tokens = text.trim().split(/\s+/);
    if (parts.length === 1) {
      const near = tokens
        .slice(0, 3)
        .findIndex((t) => (words(t)[0] || "").length > 2 && editDistance(words(t)[0], parts[0]) <= 2);
      if (near >= 0) return tokens.slice(near + 1).join(" ").replace(/^[^\p{L}\p{N}]+/u, "").trim();
    }
    if (tokens.length && words(tokens[0])[0] === parts[0]) {
      return tokens.slice(parts.length).join(" ").replace(/^[^\p{L}\p{N}]+/u, "").trim();
    }
    return text.trim();
  }

  async function transcribe(pcm, whileSpeaking, woke, addressed = woke) {
    mic.busy += 1;
    setListenState(idleState());
    try {
      const res = await fetch("/voice/transcribe", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream" },
        body: pcm,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || `transcription failed (HTTP ${res.status})`);
      if (body.ignored) {
        // Voice ID: Vulcan's own voice, or (with "Only answer my voice") not the user's.
        hooks.onIgnored(body.ignored);
        return;
      }
      let text = (body.text || "").trim();
      if (woke) text = afterWakePhrase(text);
      if (!/[\p{L}\p{N}]/u.test(text)) {
        // Just the phrase: keep listening for the request.
        if (woke) wake.windowUntil = performance.now() + WAKE.windowMs;
        return;
      }
      if (whileSpeaking && isEcho(text)) return;
      // Voice ID let it through: it was the user talking over Vulcan after all.
      if (whileSpeaking && available.speaker) stopSpeaking();
      // A mute command must be said to Vulcan: after the wake word, or starting with its name.
      const named = afterWakePhrase(text);
      if ((addressed || named !== text.trim()) && isMuteCommand(named)) {
        stopListening();
        hooks.onMute();
        return;
      }
      if ((addressed || named !== text.trim()) && isStopCommand(named)) {
        stopSpeaking();
        wake.windowUntil = 0;
        hooks.onStop();
        return;
      }
      wake.windowUntil = 0; // one request per wake word
      hooks.onTranscript(text);
    } catch (e) {
      hooks.onError(String(e.message || e));
    } finally {
      mic.busy -= 1;
      setListenState(idleState());
    }
  }

  // ---------- wake word ----------

  function wakeFrame(frame) {
    wake.chunk.push(frame);
    if (wake.chunk.length < ms(WAKE.chunkMs)) return;
    const pcm = toPcm16(wake.chunk);
    wake.chunk = [];
    if (wake.ws && wake.ready && wake.ws.readyState === WebSocket.OPEN) {
      wake.ws.send(pcm);
    } else {
      wake.backlog.push(pcm);
      if (wake.backlog.length > WAKE.backlogMs / WAKE.chunkMs) wake.backlog.shift();
    }
  }

  function onWakeWord() {
    wake.heardAt = performance.now();
    wake.windowUntil = wake.heardAt + WAKE.windowMs;
    if (mic.inUtterance) {
      wake.utteranceWoke = true;
    } else if (wake.held && wake.heardAt - wake.held.at < WAKE.lateMs) {
      // Heard in an utterance that already ended and was dropped: send it after all.
      const { frames, whileSpeaking } = wake.held;
      transcribe(toPcm16(frames), whileSpeaking, true);
    }
    wake.held = null;
    stopSpeaking(); // the phrase always interrupts Vulcan
    if (chime.on) playChime();
    hooks.onWake();
    setListenState(idleState());
  }

  function connectWake() {
    clearTimeout(wake.retry);
    if (!wake.on || !mic.stream) return;
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/voice/wake`);
    ws.binaryType = "arraybuffer";
    wake.ws = ws;
    wake.ready = false;
    ws.onmessage = (event) => {
      let m;
      try {
        m = JSON.parse(event.data);
      } catch {
        return;
      }
      if (m.type === "ready") {
        wake.ready = true;
        for (const pcm of wake.backlog) ws.send(pcm);
        wake.backlog = [];
      }
      else if (m.type === "wake") onWakeWord();
      else if (m.type === "error") hooks.onError(`Wake word: ${m.message}`);
    };
    ws.onclose = (event) => {
      if (wake.ws !== ws) return;
      wake.ws = null;
      wake.ready = false;
      // 1008: the server has the wake word off (or refused us); don't keep knocking.
      if (wake.on && mic.stream && event.code !== 1008) {
        wake.retry = setTimeout(connectWake, WAKE.retryMs);
      } else if (wake.on && event.code === 1008) {
        hooks.onError("The wake word was refused by the server.");
      }
    };
  }

  function closeWake() {
    clearTimeout(wake.retry);
    const ws = wake.ws;
    wake.ws = null;
    wake.ready = false;
    wake.chunk = [];
    wake.backlog = [];
    wake.held = null;
    if (ws) ws.close();
  }

  // Wake word on: the mic stays open and only speech after the phrase is turned into text.
  // Off: everything said while the mic is on is.
  function setWakeMode(on) {
    wake.on = on && available.wake;
    wake.windowUntil = 0;
    if (wake.on && mic.stream) connectWake();
    if (!wake.on) closeWake();
    if (mic.stream) setListenState(idleState());
  }

  // ---------- mic ----------

  async function startListening() {
    if (mic.stream || !available.stt) return;
    const ac = audioContext();
    try {
      mic.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (!mic.tapLoaded) await ac.audioWorklet.addModule("/static/voice-worklet.js");
      mic.tapLoaded = true;
    } catch (e) {
      stopListening();
      hooks.onError(`Mic unavailable: ${e.message || e}`);
      setListenState("error");
      return;
    }
    mic.rate = ac.sampleRate;
    mic.frameLen = Math.round((ac.sampleRate * FRAME_MS) / 1000);
    mic.pending = new Float32Array(0);
    mic.preRoll = [];
    mic.inUtterance = false;
    const source = ac.createMediaStreamSource(mic.stream);
    mic.node = new AudioWorkletNode(ac, "vulcan-mic-tap");
    mic.node.port.onmessage = (event) => onSamples(event.data);
    // The tap only runs while connected to the output; a silent gain keeps it from being heard.
    mic.sink = ac.createGain();
    mic.sink.gain.value = 0;
    source.connect(mic.node).connect(mic.sink).connect(ac.destination);
    if (wake.on) connectWake();
    if (ac.state !== "running") {
      // Opened without a click (the wake word, on page load): audio waits for the first one.
      const resume = () => ac.resume().then(() => setListenState(idleState()));
      document.addEventListener("pointerdown", resume, { once: true });
      document.addEventListener("keydown", resume, { once: true });
    }
    setListenState(idleState());
  }

  function stopListening() {
    closeWake();
    if (mic.node) {
      mic.node.port.onmessage = null;
      mic.node.disconnect();
    }
    if (mic.sink) mic.sink.disconnect();
    if (mic.stream) for (const t of mic.stream.getTracks()) t.stop();
    mic.stream = null;
    mic.node = null;
    mic.sink = null;
    mic.inUtterance = false;
    mic.frames = [];
    mic.bargePending = false;
    if (mic.recording) mic.recording.done(new ArrayBuffer(0));
    mic.recording = null;
    wake.windowUntil = 0;
    hooks.onPartial("");
    hooks.onLevel(0, 0);
    setListenState("off");
  }

  function isListening() {
    return mic.stream !== null;
  }

  return {
    hooks,
    checkAvailable,
    setSpeakOn,
    feed,
    finish,
    stopSpeaking,
    startListening,
    stopListening,
    setWakeMode,
    isListening,
    isSpeaking,
    recordSample,
    setChime,
    playChime,
    setSpeakEarly: (on) => {
      speaker.early = Boolean(on);
    },
    // Says a short notice (e.g. "Reading chat history.") when replies are read aloud.
    announce: (text) => {
      if (speaker.on && available.tts) say(text);
    },
    speechLags: () => speaker.lags.slice(),
    // For tests.
    _internals: { sentenceEnd, speakable, isEcho, afterWakePhrase, isMuteCommand, isStopCommand, VAD, PARTIAL, WAKE },
  };
})();
