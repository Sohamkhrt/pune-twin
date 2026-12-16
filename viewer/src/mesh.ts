// Turns one chunk's sections into ready-made vertex buffers. Pure functions, no DOM, so the worker and tests share them.
// Chunk-local frame: x east, z = -north, y up, origin at the chunk's south-west corner. The chunk mesh is placed in
// the scene by the caller, so float32 vertex coordinates stay small.

import { ShapeUtils, Vector2 } from "three";
import type { Sections } from "./chunk";

export const GRID_N = 51;
/** Lift above the ground per tier: coarser ground meshes cut corners, so ribbons sit higher to stay visible. */
export const LIFT = [0.25, 0.7, 1.6, 3.2];
const PED_EXTRA = 0.08;

export const NO_FEATURE = 0xffffffff;

export interface MeshData {
  feat: Uint32Array; // per vertex: index of the road, building or walkway it belongs to, or NO_FEATURE
  prov: Float32Array; // colours for the provenance view: green measured, amber derived, red guessed
  pos: Float32Array;
  nor: Float32Array;
  col: Float32Array;
  idx: Uint32Array;
}

/** Per-feature values kept for the inspect panel (small copies, not views of the chunk file). */
export interface Attrs {
  roads?: { id: Float64Array; lanes: Uint8Array; speed: Float32Array; width: Float32Array; src: Uint8Array; flags: Uint8Array; lit: Uint8Array };
  buildings?: { id: Float64Array; h: Float32Array; use: Uint8Array; src: Uint8Array };
  peds?: { kind: Uint8Array; src: Uint8Array; width: Float32Array };
}

export const LAMPS_PER_100M_FULL = 4; // estimate: a fully lit road gets a light every 25 m
export const LAMP_MIN_LIT = 20;

export interface ChunkMeshes {
  tier: number;
  origin: [number, number]; // chunk south-west corner, UTM metres
  size: number;
  ground: MeshData;
  roads: MeshData | null;
  peds: MeshData | null;
  buildings: MeshData | null;
  controls: { pos: Float32Array; kind: Uint8Array } | null;
  lamps: Float32Array | null; // x, y, z per street light (inferred from lighting level, finest tier only)
  attrs: Attrs;
  lines: { id: Float64Array; start: Uint32Array; count: Uint32Array; xy: Float32Array } | null; // finest tier only: where vehicles are placed
  groundGrid: Float32Array; // GRID_N x GRID_N metres, row = south to north, for height queries
  bytes: number;
}

const f32 = (s: Sections, k: string) => s[k] as Float32Array | undefined;
const u8 = (s: Sections, k: string) => s[k] as Uint8Array | undefined;
const u32 = (s: Sections, k: string) => s[k] as Uint32Array | undefined;

/** Height on the ground mesh itself: the same triangles groundMesh draws (diagonal from (c+1, r) to (c, r+1)). Clamps outside. */
export function sampleGrid(g: Float32Array, size: number, x: number, y: number): number {
  const step = size / (GRID_N - 1);
  const fx = Math.min(Math.max(x / step, 0), GRID_N - 1);
  const fy = Math.min(Math.max(y / step, 0), GRID_N - 1);
  const c = Math.min(Math.floor(fx), GRID_N - 2);
  const r = Math.min(Math.floor(fy), GRID_N - 2);
  const tx = fx - c;
  const ty = fy - r;
  const at = (rr: number, cc: number) => g[rr * GRID_N + cc]!;
  const h00 = at(r, c);
  const h10 = at(r, c + 1);
  const h01 = at(r + 1, c);
  if (tx + ty <= 1) return h00 + tx * (h10 - h00) + ty * (h01 - h00);
  const h11 = at(r + 1, c + 1);
  return h11 + (1 - tx) * (h01 - h11) + (1 - ty) * (h10 - h11);
}

/** Insert points so no segment is longer than maxSeg (a long road segment would cut through terrain between its vertices). */
export function densify(xy: Float32Array, s: number, n: number, maxSeg: number): number[] {
  const out: number[] = [xy[2 * s]!, xy[2 * s + 1]!];
  for (let k = 1; k < n; k++) {
    const x0 = xy[2 * (s + k - 1)]!;
    const y0 = xy[2 * (s + k - 1) + 1]!;
    const x1 = xy[2 * (s + k)]!;
    const y1 = xy[2 * (s + k) + 1]!;
    const parts = Math.max(1, Math.ceil(Math.hypot(x1 - x0, y1 - y0) / maxSeg));
    for (let j = 1; j <= parts; j++) out.push(x0 + ((x1 - x0) * j) / parts, y0 + ((y1 - y0) * j) / parts);
  }
  return out;
}

/** Ground samples with NaN (no DEM) replaced by the mean of the valid ones (0 if none). */
export function cleanGround(raw: Float32Array): Float32Array {
  let sum = 0;
  let n = 0;
  for (const v of raw) if (Number.isFinite(v)) (sum += v), n++;
  const fill = n ? sum / n : 0;
  return Float32Array.from(raw, (v) => (Number.isFinite(v) ? v : fill));
}

class Builder {
  pos: number[] = [];
  nor: number[] = [];
  col: number[] = [];
  prov: number[] = [];
  feat: number[] = [];
  cur = NO_FEATURE; // feature the next vertices belong to
  idx: number[] = [];
  vertex(x: number, y: number, z: number, nx: number, ny: number, nz: number, c: readonly [number, number, number], p: readonly [number, number, number] = NEUTRAL): number {
    this.pos.push(x, y, z);
    this.prov.push(p[0], p[1], p[2]);
    this.feat.push(this.cur);
    this.nor.push(nx, ny, nz);
    this.col.push(c[0], c[1], c[2]);
    return this.pos.length / 3 - 1;
  }
  done(): MeshData | null {
    if (!this.idx.length) return null;
    return {
      pos: new Float32Array(this.pos),
      nor: new Float32Array(this.nor),
      col: new Float32Array(this.col),
      prov: new Float32Array(this.prov),
      feat: Uint32Array.from(this.feat),
      idx: new Uint32Array(this.idx),
    };
  }
}

const hex = (h: number): [number, number, number] => [((h >> 16) & 255) / 255, ((h >> 8) & 255) / 255, (h & 255) / 255];

export const USE_COLORS = [0xc9a27e, 0xd8b98f, 0xb98a6b, 0x8fa8c8, 0xd7c26a, 0x9a9a9a, 0x86b58a, 0xd96b6b, 0xb08fc8, 0x7c8f6b, 0xbdbdbd].map(hex);
export const PROV = [hex(0x3fbf6f), hex(0xe0b030), hex(0xe0503c)] as const;
const NEUTRAL = hex(0x8a8f98);
const ROAD = hex(0x3b4048);
const ROAD_MINOR = hex(0x555b64);
const ROAD_BRIDGE = hex(0x6a7079);
const ROAD_TUNNEL = hex(0x2a2d33);
const WALK = hex(0xb9b3a4);
const ZEBRA = hex(0xf2f2f2);

function groundColor(h: number): [number, number, number] {
  const t = Math.min(Math.max((h - 530) / 220, 0), 1);
  return [0.28 + 0.3 * t, 0.36 + 0.22 * t, 0.24 + 0.16 * t];
}

export function groundMesh(grid: Float32Array, size: number, extra?: Float32Array): MeshData {
  const b = new Builder();
  const step = size / (GRID_N - 1);
  const h = (r: number, c: number) => grid[r * GRID_N + c]! + (extra ? extra[r * GRID_N + c]! : 0);
  for (let r = 0; r < GRID_N; r++) {
    for (let c = 0; c < GRID_N; c++) {
      const y = h(r, c);
      const dx = h(r, Math.min(c + 1, GRID_N - 1)) - h(r, Math.max(c - 1, 0));
      const dz = h(Math.min(r + 1, GRID_N - 1), c) - h(Math.max(r - 1, 0), c);
      const nx = -dx / (2 * step);
      const nz = dz / (2 * step); // z = -north, so the gradient along north flips sign
      const len = Math.hypot(nx, 1, nz);
      b.vertex(c * step, y, -r * step, nx / len, 1 / len, nz / len, groundColor(grid[r * GRID_N + c]!));
    }
  }
  for (let r = 0; r < GRID_N - 1; r++) {
    for (let c = 0; c < GRID_N - 1; c++) {
      const a = r * GRID_N + c;
      b.idx.push(a, a + 1, a + GRID_N, a + 1, a + GRID_N + 1, a + GRID_N);
    }
  }
  // Skirts hide the cracks where neighbouring chunks of different detail meet: each edge drops 8 m straight down.
  const edges: [number, number][][] = [[], [], [], []];
  for (let i = 0; i < GRID_N; i++) {
    edges[0]!.push([0, i]);
    edges[1]!.push([GRID_N - 1, i]);
    edges[2]!.push([i, 0]);
    edges[3]!.push([i, GRID_N - 1]);
  }
  for (const edge of edges) {
    const top = edge.map(([r, c]) => r * GRID_N + c);
    const low = top.map((v) => b.vertex(b.pos[3 * v]!, b.pos[3 * v + 1]! - 8, b.pos[3 * v + 2]!, 0, 1, 0, [b.col[3 * v]!, b.col[3 * v + 1]!, b.col[3 * v + 2]!]));
    for (let i = 0; i < top.length - 1; i++) b.idx.push(top[i]!, low[i]!, top[i + 1]!, top[i + 1]!, low[i]!, low[i + 1]!);
  }
  return b.done()!;
}

/** Flat ribbons along polylines, draped on the ground (or on a bridge deck / tunnel when z values are given). */
export function ribbons(
  xy: Float32Array,
  start: Uint32Array,
  count: Uint32Array,
  width: (i: number) => number,
  color: (i: number) => readonly [number, number, number],
  prov: (i: number) => readonly [number, number, number],
  heightAt: (i: number, x: number, y: number, t: number) => number,
  maxSeg = Infinity,
): MeshData | null {
  const b = new Builder();
  for (let i = 0; i < start.length; i++) {
    if (count[i]! < 2) continue;
    const pts = Float32Array.from(densify(xy, start[i]!, count[i]!, maxSeg));
    const n = pts.length / 2;
    const s = 0;
    const w = width(i) / 2;
    const c = color(i);
    const pv = prov(i);
    b.cur = i;
    const lens = [0];
    for (let k = 1; k < n; k++) {
      lens.push(lens[k - 1]! + Math.hypot(pts[2 * (s + k)]! - pts[2 * (s + k - 1)]!, pts[2 * (s + k) + 1]! - pts[2 * (s + k - 1) + 1]!));
    }
    const total = lens[n - 1]! || 1;
    const base = b.pos.length / 3;
    for (let k = 0; k < n; k++) {
      const x = pts[2 * (s + k)]!;
      const y = pts[2 * (s + k) + 1]!;
      const px = pts[2 * (s + Math.max(k - 1, 0))]!;
      const py = pts[2 * (s + Math.max(k - 1, 0)) + 1]!;
      const qx = pts[2 * (s + Math.min(k + 1, n - 1))]!;
      const qy = pts[2 * (s + Math.min(k + 1, n - 1)) + 1]!;
      let dx = qx - px;
      let dy = qy - py;
      const d = Math.hypot(dx, dy) || 1;
      dx /= d;
      dy /= d;
      // Each edge is sampled where it actually is: on a cross slope the centre height would bury one edge.
      const t = lens[k]! / total;
      b.vertex(x - dy * w, heightAt(i, x - dy * w, y + dx * w, t), -(y + dx * w), 0, 1, 0, c, pv);
      b.vertex(x + dy * w, heightAt(i, x + dy * w, y - dx * w, t), -(y - dx * w), 0, 1, 0, c, pv);
    }
    for (let k = 0; k < n - 1; k++) {
      const a = base + 2 * k;
      b.idx.push(a, a + 2, a + 1, a + 1, a + 2, a + 3);
    }
  }
  return b.done();
}

function ringArea(pts: number[][]): number {
  let a = 0;
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i]!;
    const q = pts[(i + 1) % pts.length]!;
    a += p[0]! * q[1]! - q[0]! * p[1]!;
  }
  return a / 2;
}

export function buildings(
  s: Sections,
  size: number,
  grid: Float32Array,
): MeshData | null {
  const xy = f32(s, "bd_xy");
  const start = u32(s, "bd_start");
  const count = u32(s, "bd_count");
  const hs = f32(s, "bd_h");
  const use = u8(s, "bd_use");
  const src = u8(s, "bd_src");
  if (!xy || !start || !count || !hs || !use) return null;
  const b = new Builder();
  for (let i = 0; i < start.length; i++) {
    const n = count[i]!;
    if (n < 3) continue;
    let ring: number[][] = [];
    for (let k = 0; k < n; k++) ring.push([xy[2 * (start[i]! + k)]!, xy[2 * (start[i]! + k) + 1]!]);
    if (ringArea(ring) < 0) ring = ring.reverse(); // counter-clockwise seen from above (x east, y north)
    let base = Infinity;
    for (const p of ring) base = Math.min(base, sampleGrid(grid, size, p[0]!, p[1]!));
    const top = base + Math.max(hs[i]!, 3);
    const c = USE_COLORS[Math.min(use[i]!, USE_COLORS.length - 1)]!;
    const pv = PROV[Math.min(src ? src[i]! : 2, 2)]!;
    b.cur = i;
    for (let k = 0; k < ring.length; k++) {
      const p = ring[k]!;
      const q = ring[(k + 1) % ring.length]!;
      const ex = q[0]! - p[0]!;
      const ey = q[1]! - p[1]!;
      const d = Math.hypot(ex, ey);
      if (d < 1e-3) continue;
      const ox = ey / d; // outward normal of a counter-clockwise ring; z = -north flips the second part
      const oz = ex / d;
      const v0 = b.vertex(p[0]!, base - 1, -p[1]!, ox, 0, oz, c, pv);
      const v1 = b.vertex(q[0]!, base - 1, -q[1]!, ox, 0, oz, c, pv);
      const v2 = b.vertex(q[0]!, top, -q[1]!, ox, 0, oz, c, pv);
      const v3 = b.vertex(p[0]!, top, -p[1]!, ox, 0, oz, c, pv);
      b.idx.push(v0, v1, v2, v0, v2, v3);
    }
    const tris = ShapeUtils.triangulateShape(
      ring.map((p) => new Vector2(p[0]!, p[1]!)),
      [],
    );
    const roofC: [number, number, number] = [c[0] * 0.8, c[1] * 0.8, c[2] * 0.8];
    const rv = ring.map((p) => b.vertex(p[0]!, top, -p[1]!, 0, 1, 0, roofC, pv));
    for (const t of tris) b.idx.push(rv[t[0]!]!, rv[t[2]!]!, rv[t[1]!]!);
  }
  return b.done();
}

const toF64 = (a: ArrayLike<number | bigint>) => Float64Array.from(a as ArrayLike<number>, (v) => Number(v));

function attrs(s: Sections): Attrs {
  const out: Attrs = {};
  const rid = s["rd_id"];
  if (rid) {
    out.roads = {
      id: toF64(rid as BigInt64Array),
      lanes: u8(s, "rd_lanes")!.slice(),
      speed: f32(s, "rd_speed")!.slice(),
      width: f32(s, "rd_width")!.slice(),
      src: (u8(s, "rd_src") ?? new Uint8Array(rid.length).fill(2)).slice(),
      flags: u8(s, "rd_flags")!.slice(),
      lit: (u8(s, "rd_lit") ?? new Uint8Array(rid.length)).slice(),
    };
  }
  const bid = s["bd_id"];
  if (bid) {
    out.buildings = {
      id: toF64(bid as BigInt64Array),
      h: f32(s, "bd_h")!.slice(),
      use: u8(s, "bd_use")!.slice(),
      src: (u8(s, "bd_src") ?? new Uint8Array(bid.length).fill(2)).slice(),
    };
  }
  const pk = u8(s, "pd_kind");
  if (pk) out.peds = { kind: pk.slice(), src: (u8(s, "pd_src") ?? new Uint8Array(pk.length).fill(2)).slice(), width: f32(s, "pd_width")!.slice() };
  return out;
}

/** Street lights along lit roads, alternating sides, spaced by the inferred lighting level. Positions only. */
function lamps(s: Sections, gAt: (x: number, y: number) => number): Float32Array | null {
  const xy = f32(s, "rd_xy");
  const lit = u8(s, "rd_lit");
  if (!xy || !lit) return null;
  const start = u32(s, "rd_start")!;
  const count = u32(s, "rd_count")!;
  const flags = u8(s, "rd_flags")!;
  const lanes = u8(s, "rd_lanes")!;
  const width = f32(s, "rd_width")!;
  const out: number[] = [];
  for (let i = 0; i < start.length; i++) {
    if (lit[i]! < LAMP_MIN_LIT || flags[i]! & (2 | 4) || count[i]! < 2) continue; // not tunnels or minor roads
    const spacing = 100 / ((lit[i]! / 100) * LAMPS_PER_100M_FULL);
    const half = (width[i]! > 0 ? width[i]! : lanes[i]! > 0 ? lanes[i]! * 3.3 : 6) / 2 + 1.2;
    let next = spacing / 2;
    let run = 0;
    let side = 1;
    for (let k = 1; k < count[i]!; k++) {
      const x0 = xy[2 * (start[i]! + k - 1)]!;
      const y0 = xy[2 * (start[i]! + k - 1) + 1]!;
      const x1 = xy[2 * (start[i]! + k)]!;
      const y1 = xy[2 * (start[i]! + k) + 1]!;
      const len = Math.hypot(x1 - x0, y1 - y0);
      if (len === 0) continue;
      const dx = (x1 - x0) / len;
      const dy = (y1 - y0) / len;
      while (next <= run + len) {
        const t = next - run;
        const px = x0 + dx * t - dy * half * side;
        const py = y0 + dy * t + dx * half * side;
        out.push(px, gAt(px, py), -py);
        side = -side;
        next += spacing;
      }
      run += len;
    }
  }
  return out.length ? Float32Array.from(out) : null;
}

export function buildChunk(s: Sections, tier: number, pedKinds: string[]): ChunkMeshes {
  const origin = f32(s, "origin")!;
  const size = f32(s, "size")![0]!;
  const grid = cleanGround(f32(s, "ground")!);
  const hf = f32(s, "bld_hf");
  const ground = groundMesh(grid, size, hf);
  const gAt = (x: number, y: number) => sampleGrid(grid, size, x, y);

  let roads: MeshData | null = null;
  const rdXY = f32(s, "rd_xy");
  if (rdXY) {
    const lanes = u8(s, "rd_lanes")!;
    const width = f32(s, "rd_width")!;
    const flags = u8(s, "rd_flags")!;
    const rsrc = u8(s, "rd_src");
    const zs = f32(s, "rd_zs")!;
    const ze = f32(s, "rd_ze")!;
    roads = ribbons(
      rdXY,
      u32(s, "rd_start")!,
      u32(s, "rd_count")!,
      (i) => (width[i]! > 0 ? width[i]! : lanes[i]! > 0 ? lanes[i]! * 3.3 : flags[i]! & 4 ? 3.5 : 6),
      (i) => (flags[i]! & 2 ? ROAD_TUNNEL : flags[i]! & 1 ? ROAD_BRIDGE : flags[i]! & 4 ? ROAD_MINOR : ROAD),
      (i) => PROV[Math.min(rsrc ? rsrc[i]! : 2, 2)]!,
      (i, x, y, t) => {
        const a = zs[i]!;
        const z = ze[i]!;
        return Number.isFinite(a) && Number.isFinite(z) ? a + (z - a) * t : gAt(x, y) + LIFT[tier]!;
      },
      size / (GRID_N - 1),
    );
  }

  let peds: MeshData | null = null;
  const pdXY = f32(s, "pd_xy");
  if (pdXY) {
    const kind = u8(s, "pd_kind")!;
    const width = f32(s, "pd_width")!;
    const crossing = pedKinds.indexOf("crossing");
    const psrc = u8(s, "pd_src");
    peds = ribbons(
      pdXY,
      u32(s, "pd_start")!,
      u32(s, "pd_count")!,
      (i) => Math.max(width[i]!, 1.2),
      (i) => (kind[i] === crossing ? ZEBRA : WALK),
      (i) => PROV[Math.min(psrc ? psrc[i]! : 2, 2)]!,
      (_i, x, y) => gAt(x, y) + LIFT[tier]! + PED_EXTRA,
      size / (GRID_N - 1),
    );
  }

  let controls: ChunkMeshes["controls"] = null;
  const ctXY = f32(s, "ct_xy");
  if (ctXY) {
    const pos = new Float32Array((ctXY.length / 2) * 3);
    for (let i = 0; i < ctXY.length / 2; i++) {
      pos[3 * i] = ctXY[2 * i]!;
      pos[3 * i + 1] = gAt(ctXY[2 * i]!, ctXY[2 * i + 1]!);
      pos[3 * i + 2] = -ctXY[2 * i + 1]!;
    }
    controls = { pos, kind: u8(s, "ct_kind")! };
  }

  const out: ChunkMeshes = {
    tier,
    origin: [origin[0]!, origin[1]!],
    size,
    ground,
    roads,
    peds,
    buildings: buildings(s, size, grid),
    controls,
    lamps: tier === 0 ? lamps(s, gAt) : null,
    attrs: attrs(s),
    lines: tier === 0 && s["rd_id"] ? { id: toF64(s["rd_id"] as BigInt64Array), start: u32(s, "rd_start")!.slice(), count: u32(s, "rd_count")!.slice(), xy: f32(s, "rd_xy")!.slice() } : null,
    groundGrid: grid,
    bytes: 0,
  };
  const all = [ground, out.roads, out.peds, out.buildings].filter((m): m is MeshData => !!m);
  out.bytes = all.reduce((a, m) => a + m.pos.byteLength + m.nor.byteLength + m.col.byteLength + m.idx.byteLength, 0);
  return out;
}
