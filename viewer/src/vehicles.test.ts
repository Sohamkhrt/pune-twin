import { describe, expect, it } from "vitest";
import { along, decodeFrame, decodeHello } from "./vehicles";

function hello(links: bigint[], lens: number[]): ArrayBuffer {
  const b = new ArrayBuffer(12 + 12 * links.length);
  const dv = new DataView(b);
  new Uint8Array(b).set(new TextEncoder().encode("PTSH"));
  dv.setUint32(4, 1, true);
  dv.setUint32(8, links.length, true);
  links.forEach((l, i) => {
    dv.setBigInt64(12 + 12 * i, l, true);
    dv.setFloat32(12 + 12 * i + 8, lens[i]!, true);
  });
  return b;
}

function frame(vs: { id: number; edge: number; off: number; v: number; len: number }[], t: number): ArrayBuffer {
  const b = new ArrayBuffer(20 + 24 * vs.length);
  const dv = new DataView(b);
  new Uint8Array(b).set(new TextEncoder().encode("PTSF"));
  dv.setUint32(4, 1, true);
  dv.setFloat64(8, t, true);
  dv.setUint32(16, vs.length, true);
  vs.forEach((v, i) => {
    const p = 20 + 24 * i;
    dv.setUint32(p, v.id, true);
    dv.setUint32(p + 4, v.edge, true);
    dv.setFloat32(p + 8, v.off, true);
    dv.setFloat32(p + 12, v.v, true);
    dv.setFloat32(p + 16, v.len, true);
  });
  return b;
}

describe("engine protocol", () => {
  it("decodes hello and frames with 13-digit link ids", () => {
    const h = decodeHello(hello([13000000000001n, 5n], [100, 40.5]));
    expect(Array.from(h.link)).toEqual([13000000000001, 5]);
    expect(Array.from(h.length)).toEqual([100, 40.5]);
    const f = decodeFrame(frame([{ id: 7, edge: 1, off: 12.5, v: 8, len: 4.4 }], 61.5));
    expect([f.time, f.n, f.id[0], f.edge[0], f.offset[0], f.speed[0]]).toEqual([61.5, 1, 7, 1, 12.5, 8]);
    expect(f.length[0]).toBeCloseTo(4.4, 5);
  });

  it("rejects bad magic, version and sizes", () => {
    const bad = new Uint8Array(frame([], 0));
    bad[0] = 0x58;
    expect(() => decodeFrame(bad.buffer)).toThrow("bad frame");
    expect(() => decodeFrame(frame([{ id: 1, edge: 0, off: 0, v: 0, len: 4 }], 0).slice(0, 30))).toThrow("bad frame size");
    expect(() => decodeHello(hello([1n], [1]).slice(0, 15))).toThrow("bad hello size");
    expect(() => decodeHello(new ArrayBuffer(4))).toThrow("bad hello");
  });
});

describe("along", () => {
  const xy = new Float32Array([0, 0, 10, 0, 10, 10]); // an L: east 10 m then north 10 m
  const o = { x: 0, y: 0, dx: 0, dy: 0 };
  it("finds the point and heading at a fraction of the length", () => {
    expect(along(xy, 0, 3, 0.25, o)).toBe(true);
    expect([o.x, o.y, o.dx, o.dy]).toEqual([5, 0, 1, 0]);
    along(xy, 0, 3, 0.75, o);
    expect([o.x, o.y, o.dx, o.dy]).toEqual([10, 5, 0, 1]);
  });
  it("clamps and refuses degenerate lines", () => {
    along(xy, 0, 3, 2, o);
    expect([o.x, o.y]).toEqual([10, 10]);
    along(xy, 0, 3, -1, o);
    expect([o.x, o.y]).toEqual([0, 0]);
    expect(along(xy, 0, 1, 0.5, o)).toBe(false);
    expect(along(new Float32Array([1, 1, 1, 1]), 0, 2, 0.5, o)).toBe(false);
  });
  it("respects the start offset into a shared array", () => {
    along(new Float32Array([99, 99, 0, 0, 4, 0]), 1, 2, 0.5, o);
    expect([o.x, o.y]).toEqual([2, 0]);
  });
});
