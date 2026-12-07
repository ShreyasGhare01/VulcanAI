// Vulcan HUD mic tap: hands the raw microphone samples to voice.js in batches.
// Runs on the browser's audio thread; nothing here leaves the page.
"use strict";

const BATCH = 1024;

class VulcanMicTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Float32Array(BATCH);
    this.n = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        this.buf[this.n++] = ch[i];
        if (this.n === BATCH) {
          this.port.postMessage(this.buf);
          this.buf = new Float32Array(BATCH);
          this.n = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("vulcan-mic-tap", VulcanMicTap);
