import { describe, expect, it } from "vitest";
import {
  PLAYBACK_BUFFER_S,
  chunkSeconds,
  decodePcm16,
  drainSeconds,
  initialPlayback,
  parseControl,
  parseFrame,
  planChunk,
  planClear,
  socketUrl,
} from "@/lib/live-audio";

describe("decodePcm16", () => {
  it("reads little-endian signed 16-bit samples as -1..1", () => {
    const out = decodePcm16(new Uint8Array([0x00, 0x40, 0x00, 0x80, 0x00, 0x00, 0xff, 0x7f]));
    expect(Array.from(out)).toEqual([0.5, -1, 0, 32767 / 32768]);
  });
  it("ignores a dangling odd byte", () => {
    expect(decodePcm16(new Uint8Array([0x00, 0x40, 0x01])).length).toBe(1);
  });
  it("handles a view into a larger buffer", () => {
    const whole = new Uint8Array([9, 9, 0x00, 0x40, 9]);
    expect(Array.from(decodePcm16(whole.subarray(2, 4)))).toEqual([0.5]);
  });
});

describe("chunkSeconds", () => {
  it("is bytes / 2 / rate", () => {
    expect(chunkSeconds(1600, 8000)).toBeCloseTo(0.1);
    expect(chunkSeconds(3200, 16000)).toBeCloseTo(0.1);
  });
});

describe("planChunk", () => {
  it("starts the first chunk a little ahead of now, to absorb network jitter", () => {
    const { startAt, state } = planChunk(initialPlayback, "agent", 0.1, 10);
    expect(startAt).toBeCloseTo(10 + PLAYBACK_BUFFER_S);
    expect(state.agentEnd).toBeCloseTo(10 + PLAYBACK_BUFFER_S + 0.1);
  });

  it("queues chunks back to back even when they arrive at the same moment (agent audio is faster than real time)", () => {
    let st = initialPlayback;
    const starts: number[] = [];
    for (let i = 0; i < 4; i += 1) {
      const p = planChunk(st, "agent", 0.1, 10);
      starts.push(p.startAt);
      st = p.state;
    }
    expect(starts[1] - starts[0]).toBeCloseTo(0.1);
    expect(starts[3] - starts[0]).toBeCloseTo(0.3);
  });

  it("continues seamlessly while the queue is still ahead of the clock", () => {
    const first = planChunk(initialPlayback, "agent", 0.1, 10);
    const second = planChunk(first.state, "agent", 0.1, 10.1);
    expect(second.startAt).toBeCloseTo(first.startAt + 0.1);
  });

  it("starts over, with a fresh buffer, after the queue ran dry", () => {
    const first = planChunk(initialPlayback, "agent", 0.1, 10);
    const later = planChunk(first.state, "agent", 0.1, 20);
    expect(later.startAt).toBeCloseTo(20 + PLAYBACK_BUFFER_S);
  });

  it("keeps the caller's queue separate from the agent's", () => {
    const agent = planChunk(initialPlayback, "agent", 2, 10);
    const caller = planChunk(agent.state, "caller", 0.1, 10.5);
    expect(caller.startAt).toBeCloseTo(10.5 + PLAYBACK_BUFFER_S);
    expect(caller.state.agentEnd).toBe(agent.state.agentEnd);
  });

  it("does not modify the state it was given", () => {
    const before = { ...initialPlayback };
    planChunk(initialPlayback, "agent", 0.1, 10);
    expect(initialPlayback).toEqual(before);
  });
});

describe("planClear", () => {
  it("forgets the agent's queued speech, as a phone does when the line is cut, and keeps the caller's", () => {
    let st = planChunk(initialPlayback, "agent", 5, 10).state;
    st = planChunk(st, "caller", 1, 10).state;
    const cleared = planClear(st);
    expect(cleared.agentEnd).toBe(0);
    expect(cleared.callerEnd).toBe(st.callerEnd);
    expect(planChunk(cleared, "agent", 0.1, 11).startAt).toBeCloseTo(11 + PLAYBACK_BUFFER_S);
  });
});

describe("parseFrame", () => {
  it("splits the kind byte from the PCM", () => {
    const f = parseFrame(new Uint8Array([0, 1, 2, 3, 4]).buffer);
    expect(f?.kind).toBe("agent");
    expect(Array.from(f!.pcm)).toEqual([1, 2, 3, 4]);
    expect(parseFrame(new Uint8Array([1, 9, 9]).buffer)?.kind).toBe("caller");
  });
  it("recognises a cut", () => {
    expect(parseFrame(new Uint8Array([2]).buffer)).toEqual({ kind: "clear", pcm: new Uint8Array(0) });
  });
  it("rejects empty and unknown frames", () => {
    expect(parseFrame(new ArrayBuffer(0))).toBeNull();
    expect(parseFrame(new Uint8Array([7, 1]).buffer)).toBeNull();
  });
});

describe("parseControl", () => {
  it("reads the format and the end", () => {
    expect(parseControl('{"type":"format","sample_rate":8000,"codec":"mulaw"}')).toEqual({
      type: "format", sampleRate: 8000, codec: "mulaw",
    });
    expect(parseControl('{"type":"end"}')).toEqual({ type: "end" });
  });
  it("ignores anything else", () => {
    expect(parseControl("nope")).toBeNull();
    expect(parseControl('{"type":"format","sample_rate":"x"}')).toBeNull();
    expect(parseControl('{"type":"other"}')).toBeNull();
  });
});

describe("socketUrl", () => {
  const here = { protocol: "https:", host: "app.example.com" };
  it("keeps a relative API base on the page's own host, secure when the page is", () => {
    expect(socketUrl("/api/v1", "/simulator/runs/r1/listen?ticket=t", here)).toBe(
      "wss://app.example.com/api/v1/simulator/runs/r1/listen?ticket=t",
    );
    expect(socketUrl("/api/v1", "/x", { protocol: "http:", host: "localhost:3000" })).toBe(
      "ws://localhost:3000/api/v1/x",
    );
  });
  it("follows an absolute API base", () => {
    expect(socketUrl("https://api.example.com/api/v1", "/x", here)).toBe("wss://api.example.com/api/v1/x");
    expect(socketUrl("http://localhost:8000/api/v1/", "/x", here)).toBe("ws://localhost:8000/api/v1/x");
  });
});


describe("drainSeconds", () => {
  it("is how long the audio already queued will keep playing", () => {
    const st = planChunk(planChunk(initialPlayback, "agent", 5, 10).state, "caller", 1, 10).state;
    expect(drainSeconds(st, 10)).toBeCloseTo(PLAYBACK_BUFFER_S + 5);
    expect(drainSeconds(st, 12)).toBeCloseTo(PLAYBACK_BUFFER_S + 3);
  });
  it("is zero when nothing is queued or it has all been played", () => {
    expect(drainSeconds(initialPlayback, 10)).toBe(0);
    const st = planChunk(initialPlayback, "agent", 1, 10).state;
    expect(drainSeconds(st, 100)).toBe(0);
  });
  it("covers whichever side has audio queued the longest", () => {
    const st = planChunk(planChunk(initialPlayback, "agent", 1, 10).state, "caller", 4, 10).state;
    expect(drainSeconds(st, 10)).toBeCloseTo(PLAYBACK_BUFFER_S + 4);
  });
});
