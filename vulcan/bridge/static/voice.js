// Vulcan HUD local voice: microphone capture, voice-activity detection, barge-in and playback.
// Speech-to-text (faster-whisper) and text-to-speech (Piper) run in the bridge on this computer
// (POST /voice/transcribe and /voice/speak). The browser's own speech services are never used,
// because some of them send audio or text to the cloud.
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

  const hooks = {
    onTranscript: (_text) => {},
    onListenState: (_state) => {}, // off | listening | hearing | transcribing | error
    onSpeakingChange: (_speaking) => {},
    onError: (_message) => {},
  };

  let ctx = null;
  let available = { stt: false, tts: false };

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
    generation: 0, // bumped by stop(): audio still on its way for an older one is dropped
    queue: [], // promises of AudioBuffers, in reading order
    playing: null, // the AudioBufferSourceNode playing now
    pumping: false,
    offsets: new WeakMap(), // reply -> how much of its text has been queued
    recent: [], // { text, at } spoken lately, to spot Vulcan hearing itself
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
  // comma so speech can start before the model finishes them.
  function sentenceEnd(text) {
    let end = 0;
    const re = /[.!?…]+["')\]]*(?=\s)|\n+/g;
    let m;
    while ((m = re.exec(text)) !== null) end = m.index + m[0].length;
    if (end === 0 && text.length > 180) {
      const comma = text.lastIndexOf(", ", 180);
      if (comma > 40) end = comma + 1;
    }
    return end;
  }

  function say(raw) {
    const text = speakable(raw);
    if (!text || !/[\p{L}\p{N}]/u.test(text)) return;
    const gen = speaker.generation;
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
    speaker.queue.push({ gen, audio });
    setSpeaking();
    pump();
  }

  async function pump() {
    if (speaker.pumping) return;
    speaker.pumping = true;
    try {
      while (speaker.queue.length) {
        const { gen, audio } = speaker.queue[0];
        const buffer = await audio;
        if (gen !== speaker.generation) continue; // stop() already cleared the queue
        speaker.queue.shift();
        if (!buffer) continue;
        await new Promise((resolve) => {
          const src = audioContext().createBufferSource();
          src.buffer = buffer;
          src.connect(audioContext().destination);
          src.onended = resolve;
          speaker.playing = src;
          setSpeaking();
          src.start();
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
    const end = sentenceEnd(text.slice(from));
    if (end === 0) return;
    speaker.offsets.set(reply, from + end);
    say(text.slice(from, from + end));
  }

  // The reply is complete: speak whatever is left.
  function finish(reply, text) {
    if (!speaker.on || !available.tts) return;
    const from = speaker.offsets.get(reply) || 0;
    speaker.offsets.set(reply, text.length);
    say(text.slice(from));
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
    startedWhileSpeaking: false,
    preRoll: [], // last few frames before an onset
    frames: [], // the utterance being recorded
    voicedFrames: 0,
    busy: 0, // transcriptions in flight
    tapLoaded: false,
  };

  function setListenState(s) {
    mic.state = s;
    hooks.onListenState(s);
  }

  function idleState() {
    if (!mic.stream) return mic.busy ? "transcribing" : "off";
    if (mic.inUtterance) return "hearing";
    return mic.busy ? "transcribing" : "listening";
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

    if (!mic.inUtterance) {
      // Track the noise floor only between utterances: fall fast, rise slowly.
      mic.floor = rms < mic.floor ? mic.floor * 0.9 + rms * 0.1 : mic.floor * 0.995 + rms * 0.005;
      mic.preRoll.push(frame);
      if (mic.preRoll.length > ms(VAD.preRollMs)) mic.preRoll.shift();
      // Speech dips between syllables, so a quiet frame takes one back instead of resetting.
      mic.loud = rms > threshold ? mic.loud + 1 : Math.max(0, mic.loud - 1);
      if (mic.loud >= ms(talking ? VAD.speakingOnsetMs : VAD.onsetMs)) {
        mic.inUtterance = true;
        mic.startedWhileSpeaking = talking;
        mic.frames = mic.preRoll;
        mic.preRoll = [];
        mic.voicedFrames = mic.loud;
        mic.quiet = 0;
        if (talking) stopSpeaking(); // barge-in: the user is talking over Vulcan
        setListenState("hearing");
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
    const tooLong = mic.frames.length >= ms(VAD.maxUtteranceMs);
    if (mic.quiet >= ms(VAD.hangoverMs) || tooLong) endUtterance();
  }

  function endUtterance() {
    const frames = mic.frames;
    const voiced = mic.voicedFrames;
    const whileSpeaking = mic.startedWhileSpeaking;
    mic.inUtterance = false;
    mic.frames = [];
    mic.loud = 0;
    mic.quiet = 0;
    if (voiced < ms(VAD.minSpeechMs)) {
      setListenState(idleState());
      return;
    }
    transcribe(toPcm16(frames), whileSpeaking);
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

  async function transcribe(pcm, whileSpeaking) {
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
      const text = (body.text || "").trim();
      if (!/[\p{L}\p{N}]/u.test(text)) return;
      if (whileSpeaking && isEcho(text)) return;
      hooks.onTranscript(text);
    } catch (e) {
      hooks.onError(String(e.message || e));
    } finally {
      mic.busy -= 1;
      setListenState(idleState());
    }
  }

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
    setListenState("listening");
  }

  function stopListening() {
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
    isListening,
    isSpeaking,
    // For tests.
    _internals: { sentenceEnd, speakable, isEcho, VAD },
  };
})();
