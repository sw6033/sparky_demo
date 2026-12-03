"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readNdjsonStream, PcmStreamPlayer, VoiceController, downsampleTo24kInt16, int16ChunksToBase64 } = require("../web/voice.js");

test("VoiceController submits the recording when the final stream chunk cannot be confirmed", async t => {
  const originalRecorder = globalThis.MediaRecorder;
  t.after(() => { globalThis.MediaRecorder = originalRecorder; });
  globalThis.MediaRecorder = class {
    start() { this.state = "recording"; }
    stop() {
      this.state = "inactive";
      this.ondataavailable({ data: new Blob([new Uint8Array(480)]) });
      this.finished = this.onstop();
    }
  };

  for (const [label, upload, expectStream] of [
    ["acknowledged", async () => ({ ok: true }), "tail-stream"],
    ["failed", async () => { throw new Error("upload failed"); }, null],
    ["timed out", () => new Promise(() => {}), null],
  ]) {
    await t.test(label, async () => {
      const cancelled = [];
      const utterances = [];
      const voice = new VoiceController({
        player: { speaking: false },
        onAsrChunk: upload,
        onAsrCancel: id => cancelled.push(id),
        onUtterance: (...args) => utterances.push(args),
        onError: error => { throw error; },
      });
      voice.active = true;
      voice.stream = {};
      voice._beginSegmentRecorder();
      voice.speechStartedAt = Date.now() - 700;
      voice.lastVoiceAt = Date.now() - 200;
      voice.asrStreamId = "tail-stream";
      voice.pendingPcm = [new Int16Array([123])];
      voice.pendingSamples = 1;
      const recorder = voice.recorder;
      voice.finishUtterance();
      await recorder.finished;
      assert.equal(utterances.length, 1);
      assert.equal(Buffer.from(utterances[0][0], "base64").length, 480);
      assert.equal(utterances[0][3], expectStream);
      assert.deepEqual(cancelled, expectStream ? [] : ["tail-stream"]);
    });
  }
});

test("readNdjsonStream parses split UTF-8 NDJSON chunks cleanly", async () => {
  const encoder = new TextEncoder();
  const payload = [
    JSON.stringify({ type: "transcript", text: "我喜欢恐龙" }),
    JSON.stringify({ type: "sentence", segment: 0, text: "恐龙 is awesome!" }),
    JSON.stringify({ type: "complete", turn_id: "t1" }),
  ].join("\n") + "\n";

  const bytes = encoder.encode(payload);
  let offset = 0;
  const fakeResponse = {
    ok: true,
    body: {
      getReader() {
        return {
          async read() {
            if (offset >= bytes.length) return { done: true, value: undefined };
            const slice = bytes.slice(offset, offset + 13);
            offset += 13;
            return { done: false, value: slice };
          },
          async cancel() {},
          releaseLock() {},
        };
      },
    },
  };

  const events = [];
  await readNdjsonStream(fakeResponse, ev => events.push(ev));
  assert.equal(events.length, 3);
  assert.equal(events[0].text, "我喜欢恐龙");
  assert.equal(events[1].text, "恐龙 is awesome!");
  assert.equal(events[2].type, "complete");
});

test("PcmStreamPlayer schedules 16-bit PCM chunks and emits delivery & interruption receipts", () => {
  const createdSources = [];
  class FakeAudioContext {
    constructor() {
      this.state = "running";
      this.currentTime = 1.0;
      this.destination = {};
    }
    createAnalyser() {
      return {
        fftSize: 512,
        connect() {},
        getFloatTimeDomainData(arr) { arr.fill(0.05); },
      };
    }
    createBuffer(_ch, length, rate) {
      const data = new Float32Array(length);
      return {
        duration: length / rate,
        getChannelData: () => data,
      };
    }
    createBufferSource() {
      const src = {
        buffer: null,
        onended: null,
        startedAt: null,
        stopped: false,
        connect() {},
        start(when) { this.startedAt = when; },
        stop() { this.stopped = true; },
      };
      createdSources.push(src);
      return src;
    }
    resume() { return Promise.resolve(); }
  }

  global.window = { AudioContext: FakeAudioContext };
  global.atob = b64 => Buffer.from(b64, "base64").toString("binary");
  global.requestAnimationFrame = () => 1;
  global.cancelAnimationFrame = () => {};

  const receipts = [];
  const player = new PcmStreamPlayer({
    onSegmentReceipt: (replyId, seg, status) => receipts.push({ replyId, seg, status }),
  });

  player.beginTurn(null);
  const pcmChunk = Buffer.alloc(480, 0);
  pcmChunk.writeInt16LE(8192, 0);
  player.enqueuePcmBase64(pcmChunk.toString("base64"), 24000, 0);
  player.markSegmentStreamDone(0);

  // Reply ID arrives slightly after first PCM chunk (pipelined!) -> retroactively flushes started receipt
  player.attachReplyId("reply-123");
  assert.deepEqual(receipts, [{ replyId: "reply-123", seg: 0, status: "started" }]);

  // Simulate natural playback end of segment 0
  createdSources[0].onended();
  assert.deepEqual(receipts, [
    { replyId: "reply-123", seg: 0, status: "started" },
    { replyId: "reply-123", seg: 0, status: "complete" },
  ]);

  // Now enqueue segment 1 and interrupt mid-playback -> emits interrupted receipt!
  player.enqueuePcmBase64(pcmChunk.toString("base64"), 24000, 1);
  player.stop(true);
  assert.equal(receipts[receipts.length - 1].status, "interrupted");
  assert.equal(receipts[receipts.length - 1].seg, 1);
});

test("downsampleTo24kInt16 and int16ChunksToBase64 pack 24kHz PCM16 cleanly", () => {
  global.btoa = bin => Buffer.from(bin, "binary").toString("base64");

  // 48kHz -> 24kHz averages pairs and clamps out-of-range floats
  const src48k = new Float32Array([0.5, 0.5, -1.5, -0.5, 0.0, 1.0]);
  const pcm24k = downsampleTo24kInt16(src48k, 48000);
  assert.equal(pcm24k.length, 3);
  assert.equal(pcm24k[0], Math.round(0.5 * 32767));
  assert.equal(pcm24k[1], -32768);
  assert.equal(pcm24k[2], Math.round(0.5 * 32767));

  const b64 = int16ChunksToBase64([pcm24k.subarray(0, 2), pcm24k.subarray(2)]);
  const decoded = Buffer.from(b64, "base64");
  assert.equal(decoded.length, 6);
  assert.equal(decoded.readInt16LE(0), pcm24k[0]);
  assert.equal(decoded.readInt16LE(2), -32768);
  assert.equal(decoded.readInt16LE(4), pcm24k[2]);
});
