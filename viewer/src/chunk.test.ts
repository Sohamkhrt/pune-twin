import { describe, expect, it } from "vitest";
import { pack, unpack } from "./chunk";

describe("chunk container", () => {
  it("round-trips every dtype", () => {
    const buf = pack({
      origin: { dtype: "f32", data: [369000, 2046000] },
      rd_id: { dtype: "i32", data: [1, -2, 3] },
      rd_lanes: { dtype: "u8", data: [2, 4, 1] },
    });
    const s = unpack(buf);
    expect(Array.from(s.origin as Float32Array)).toEqual([369000, 2046000]);
    expect(Array.from(s.rd_id as Int32Array)).toEqual([1, -2, 3]);
    expect(Array.from(s.rd_lanes as Uint8Array)).toEqual([2, 4, 1]);
  });

  it("rejects malformed files", () => {
    expect(() => unpack(new ArrayBuffer(4))).toThrow("truncated header");
    const bad = new Uint8Array(pack({ a: { dtype: "u8", data: [1] } }));
    bad[0] = 0x58;
    expect(() => unpack(bad.buffer)).toThrow("not a chunk file");
    const cut = pack({ a: { dtype: "f32", data: [1, 2, 3, 4] } }).slice(0, 60);
    expect(() => unpack(cut)).toThrow("section outside file");
    const unaligned = new Uint8Array(pack({ a: { dtype: "u8", data: [1] } }));
    new DataView(unaligned.buffer).setBigUint64(12 + 32, 53n, true);
    expect(() => unpack(unaligned.buffer)).toThrow("section outside file");
    const dtype = new Uint8Array(pack({ a: { dtype: "u8", data: [1] } }));
    dtype.set(new TextEncoder().encode("zz"), 12 + 16);
    expect(() => unpack(dtype.buffer)).toThrow("unknown dtype");
  });
});
