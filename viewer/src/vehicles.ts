// Live vehicles from the Rust engine (ws://127.0.0.1:<port>): decoding, placement on road polylines, instanced drawing.
import { BoxGeometry, Color, InstancedMesh, Matrix4, MeshLambertMaterial, Quaternion, Vector3, type Scene } from "three";

export interface Hello {
  link: Float64Array; // link id per engine edge
  length: Float32Array; // edge length, ground metres
}

export interface Frame {
  time: number;
  n: number;
  id: Uint32Array;
  edge: Uint32Array;
  offset: Float32Array;
  speed: Float32Array;
  length: Float32Array;
}

const VEHICLE_BYTES = 24;

export function decodeHello(buf: ArrayBuffer): Hello {
  const dv = new DataView(buf);
  if (buf.byteLength < 12 || dv.getUint32(0, true) !== 0x48535450 /* "PTSH" */ || dv.getUint32(4, true) !== 1) throw new Error("bad hello");
  const n = dv.getUint32(8, true);
  if (buf.byteLength !== 12 + 12 * n) throw new Error("bad hello size");
  const link = new Float64Array(n);
  const length = new Float32Array(n);
  for (let e = 0; e < n; e++) {
    link[e] = Number(dv.getBigInt64(12 + 12 * e, true));
    length[e] = dv.getFloat32(12 + 12 * e + 8, true);
  }
  return { link, length };
}

export function decodeFrame(buf: ArrayBuffer): Frame {
  const dv = new DataView(buf);
  if (buf.byteLength < 20 || dv.getUint32(0, true) !== 0x46535450 /* "PTSF" */ || dv.getUint32(4, true) !== 1) throw new Error("bad frame");
  const n = dv.getUint32(16, true);
  if (buf.byteLength !== 20 + VEHICLE_BYTES * n) throw new Error("bad frame size");
  const f: Frame = { time: dv.getFloat64(8, true), n, id: new Uint32Array(n), edge: new Uint32Array(n), offset: new Float32Array(n), speed: new Float32Array(n), length: new Float32Array(n) };
  for (let i = 0; i < n; i++) {
    const p = 20 + VEHICLE_BYTES * i;
    f.id[i] = dv.getUint32(p, true);
    f.edge[i] = dv.getUint32(p + 4, true);
    f.offset[i] = dv.getFloat32(p + 8, true);
    f.speed[i] = dv.getFloat32(p + 12, true);
    f.length[i] = dv.getFloat32(p + 16, true);
  }
  return f;
}

/** Point and heading at fraction t (0..1) along a polyline stored as x, y pairs in `xy[start*2 ...]`. Returns false if degenerate. */
export function along(xy: Float32Array, start: number, count: number, t: number, out: { x: number; y: number; dx: number; dy: number }): boolean {
  if (count < 2) return false;
  let total = 0;
  for (let k = 1; k < count; k++) total += Math.hypot(xy[2 * (start + k)]! - xy[2 * (start + k - 1)]!, xy[2 * (start + k) + 1]! - xy[2 * (start + k - 1) + 1]!);
  if (total === 0) return false;
  let want = Math.min(Math.max(t, 0), 1) * total;
  for (let k = 1; k < count; k++) {
    const x0 = xy[2 * (start + k - 1)]!;
    const y0 = xy[2 * (start + k - 1) + 1]!;
    const x1 = xy[2 * (start + k)]!;
    const y1 = xy[2 * (start + k) + 1]!;
    const len = Math.hypot(x1 - x0, y1 - y0);
    if (want <= len || k === count - 1) {
      const u = len === 0 ? 0 : Math.min(want / len, 1);
      out.x = x0 + (x1 - x0) * u;
      out.y = y0 + (y1 - y0) * u;
      out.dx = len === 0 ? 1 : (x1 - x0) / len;
      out.dy = len === 0 ? 0 : (y1 - y0) / len;
      return true;
    }
    want -= len;
  }
  return false;
}

/** Where a link's polyline is, in UTM metres (chunk origin already added). */
export type Locate = (linkId: number) => { xy: Float32Array; start: number; count: number; ox: number; oy: number; ground: (e: number, n: number) => number } | null;

const MAX_VEHICLES = 20000;
const LANE_OFFSET_M = 1.6; // drive on the left, as in India

export class Vehicles {
  readonly mesh: InstancedMesh;
  hello: Hello | null = null;
  frame: Frame | null = null;
  status = "not connected";
  placed = 0;
  skipped = 0;
  private ws: WebSocket | null = null;
  private tmp = { x: 0, y: 0, dx: 1, dy: 0 };
  private m4 = new Matrix4();
  private q = new Quaternion();
  private pos = new Vector3();
  private scale = new Vector3();
  private up = new Vector3(0, 1, 0);

  constructor(scene: Scene, private origin: [number, number], private locate: Locate) {
    this.mesh = new InstancedMesh(new BoxGeometry(1, 1, 1), new MeshLambertMaterial(), MAX_VEHICLES);
    this.mesh.count = 0;
    this.mesh.frustumCulled = false;
    scene.add(this.mesh);
  }

  connect(url: string): void {
    this.ws?.close();
    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    this.status = "connecting";
    ws.onopen = () => (this.status = "waiting for the engine");
    ws.onclose = () => {
      this.status = "engine not connected";
      this.hello = null;
      this.frame = null;
      this.mesh.count = 0;
    };
    ws.onmessage = (e) => {
      if (typeof e.data === "string") return;
      try {
        const head = new DataView(e.data as ArrayBuffer).getUint32(0, true);
        if (head === 0x48535450) {
          this.hello = decodeHello(e.data as ArrayBuffer);
          this.status = "running";
        } else if (this.hello) this.frame = decodeFrame(e.data as ArrayBuffer);
      } catch (err) {
        this.status = `bad message: ${err}`;
        ws.close();
      }
    };
  }

  send(cmd: "pause" | "play" | `speed ${number}`): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(cmd);
  }

  /** Rebuild the instance matrices from the latest frame. Vehicles on links with no loaded finest-tier chunk are skipped. */
  update(highlight: Set<number> = new Set()): void {
    const f = this.frame;
    const h = this.hello;
    if (!f || !h) return;
    const color = new Color();
    let k = 0;
    this.skipped = 0;
    for (let i = 0; i < f.n && k < MAX_VEHICLES; i++) {
      const e = f.edge[i]!;
      if (e >= h.link.length) continue;
      const loc = this.locate(h.link[e]!);
      if (!loc || !along(loc.xy, loc.start, loc.count, f.offset[i]! / h.length[e]!, this.tmp)) {
        this.skipped++;
        continue;
      }
      const { x, y, dx, dy } = this.tmp;
      // Drive on the left: shift against the right-hand normal (dy, -dx).
      const sx = loc.ox + x - dy * LANE_OFFSET_M;
      const sy = loc.oy + y + dx * LANE_OFFSET_M;
      this.pos.set(sx - this.origin[0], loc.ground(sx, sy) + 1.0, -(sy - this.origin[1])); // road lift 0.25 + half the box height
      this.q.setFromAxisAngle(this.up, Math.atan2(dy, dx)); // scene x east, z = -north: a turn of atan2(north, east) about +y points along (dx, -dy)
      this.scale.set(f.length[i]!, 1.5, 1.8);
      this.m4.compose(this.pos, this.q, this.scale);
      this.mesh.setMatrixAt(k, this.m4);
      const slow = Math.min(f.speed[i]! / 14, 1);
      this.mesh.setColorAt(k, highlight.has(f.id[i]!) ? color.setHex(0xffffff) : color.setRGB(0.9 - 0.6 * slow, 0.25 + 0.6 * slow, 0.2));
      k++;
    }
    this.placed = k;
    this.mesh.count = k;
    this.mesh.instanceMatrix.needsUpdate = true;
    if (this.mesh.instanceColor) this.mesh.instanceColor.needsUpdate = true;
  }
}
