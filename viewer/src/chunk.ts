// Reader for the PTWC chunk container written by pipeline/pune_twin/bake.py (little endian, 8-byte aligned).
// Mirrors bake.unpack: anything malformed throws instead of reading outside the buffer.

const HEADER = 12;
const ENTRY = 40;

type TypedArray = Uint8Array | Uint16Array | Uint32Array | Int32Array | BigInt64Array | Float32Array;

const DTYPES: Record<string, { size: number; make: (b: ArrayBuffer, off: number, n: number) => TypedArray }> = {
  u8: { size: 1, make: (b, o, n) => new Uint8Array(b, o, n) },
  u16: { size: 2, make: (b, o, n) => new Uint16Array(b, o, n) },
  u32: { size: 4, make: (b, o, n) => new Uint32Array(b, o, n) },
  i32: { size: 4, make: (b, o, n) => new Int32Array(b, o, n) },
  i64: { size: 8, make: (b, o, n) => new BigInt64Array(b, o, n) },
  f32: { size: 4, make: (b, o, n) => new Float32Array(b, o, n) },
};

export type Sections = Record<string, TypedArray>;

function cstr(bytes: Uint8Array): string {
  const end = bytes.indexOf(0);
  return new TextDecoder().decode(end < 0 ? bytes : bytes.subarray(0, end));
}

export function unpack(buf: ArrayBuffer): Sections {
  if (buf.byteLength < HEADER) throw new Error("truncated header");
  const dv = new DataView(buf);
  if (cstr(new Uint8Array(buf, 0, 4)) !== "PTWC" || dv.getUint32(4, true) !== 1) throw new Error("not a chunk file");
  const n = dv.getUint32(8, true);
  if (HEADER + ENTRY * n > buf.byteLength) throw new Error("truncated section table");
  const out: Sections = {};
  for (let i = 0; i < n; i++) {
    const p = HEADER + ENTRY * i;
    const name = cstr(new Uint8Array(buf, p, 16));
    const dt = DTYPES[cstr(new Uint8Array(buf, p + 16, 8))];
    if (!dt) throw new Error("unknown dtype");
    const count = Number(dv.getBigUint64(p + 24, true));
    const off = Number(dv.getBigUint64(p + 32, true));
    if (off % 8 !== 0 || count > buf.byteLength || off + count * dt.size > buf.byteLength) {
      throw new Error("section outside file");
    }
    out[name] = dt.make(buf, off, count);
  }
  return out;
}

/** Writer used by the tests (and handy for fixtures); same layout as bake.pack. */
export function pack(sections: Record<string, { dtype: string; data: ArrayLike<number> }>): ArrayBuffer {
  const names = Object.keys(sections);
  let off = HEADER + ENTRY * names.length;
  const placed = names.map((name) => {
    off += (8 - (off % 8)) % 8;
    const s = sections[name]!;
    const dt = DTYPES[s.dtype]!;
    const at = off;
    off += s.data.length * dt.size;
    return { name, s, dt, at };
  });
  const buf = new ArrayBuffer(off);
  const dv = new DataView(buf);
  new Uint8Array(buf).set(new TextEncoder().encode("PTWC"), 0);
  dv.setUint32(4, 1, true);
  dv.setUint32(8, names.length, true);
  placed.forEach(({ name, s, dt, at }, i) => {
    const p = HEADER + ENTRY * i;
    new Uint8Array(buf).set(new TextEncoder().encode(name), p);
    new Uint8Array(buf).set(new TextEncoder().encode(s.dtype), p + 16);
    dv.setBigUint64(p + 24, BigInt(s.data.length), true);
    dv.setBigUint64(p + 32, BigInt(at), true);
    (dt.make(buf, at, s.data.length) as Float32Array).set(s.data as ArrayLike<number> as number[]);
  });
  return buf;
}
