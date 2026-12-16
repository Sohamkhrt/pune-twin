// Chunk store: manifest, worker pool, byte-budgeted LRU cache and the three.js objects for each loaded chunk.
import {
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  Color,
  DoubleSide,
  Group,
  InstancedMesh,
  Matrix4,
  Mesh,
  MeshLambertMaterial,
} from "three";
import { key, SIZES, type Node } from "./lod";
import { sampleGrid, type ChunkMeshes, type MeshData } from "./mesh";
import type { Request, Response } from "./worker";

export interface Manifest {
  origin: [number, number];
  tiers: { tier: number; size_m: number; chunks: string[]; bytes: number }[];
  ped_kinds: string[];
  control_kinds: string[];
  use_classes: string[];
  provenance?: { road_lanes: string[]; building_height: string[]; walkway: string[] };
}

interface Entry {
  node: Node;
  meshes: ChunkMeshes;
  group: Group;
  bytes: number;
  used: number;
}

const material = new MeshLambertMaterial({ vertexColors: true, side: DoubleSide });
// (polygonOffset has no effect with the logarithmic depth buffer, so roads are lifted in the geometry instead: see LIFT.)
const groundMaterial = material;
const poleGeo = new BoxGeometry(1, 1, 1);
const lampGeo = new BoxGeometry(0.18, 7, 0.18).translate(0, 3.5, 0);
const lampMaterial = new MeshLambertMaterial({ color: 0xcfd3d8 });
const LAMP_PROV = new Color(0xe0503c); // street lights are always placed from an inferred lighting level
const CONTROL_STYLE: Record<string, { h: number; w: number; color: number }> = {
  signal: { h: 5, w: 0.5, color: 0xff3b30 },
  crossing: { h: 1, w: 0.5, color: 0xffffff },
  calming: { h: 0.3, w: 1.5, color: 0xffcc00 },
  stop: { h: 3, w: 0.5, color: 0xd62d20 },
  give_way: { h: 3, w: 0.5, color: 0xfff1a8 },
  level_crossing: { h: 3, w: 1, color: 0xff8c00 },
  toll: { h: 4, w: 2, color: 0x00a3ff },
};

function geometry(m: MeshData): BufferGeometry {
  const g = new BufferGeometry();
  g.setAttribute("position", new BufferAttribute(m.pos, 3));
  g.setAttribute("normal", new BufferAttribute(m.nor, 3));
  g.setAttribute("color", new BufferAttribute(m.col, 3));
  g.userData = { col: g.getAttribute("color"), prov: new BufferAttribute(m.prov, 3), feat: m.feat };
  g.setIndex(new BufferAttribute(m.idx, 1));
  g.computeBoundingSphere();
  return g;
}

export class Store {
  readonly entries = new Map<string, Entry>();
  private exist = new Set<string>();
  private pending = new Map<number, { node: Node; done: () => void }>();
  private inflight = new Set<string>();
  private failed = new Set<string>();
  private workers: Worker[] = [];
  private next = 0;
  private turn = 0;
  private links = new Map<number, { entry: Entry; i: number }>(); // link id -> its polyline in a loaded finest-tier chunk
  provenance = false;
  budgetBytes = 700e6;
  loadedBytes = 0;

  constructor(
    readonly manifest: Manifest,
    private baseUrl: string,
    private onLoaded: () => void,
    workers = 3,
  ) {
    for (const t of manifest.tiers) for (const c of t.chunks) this.exist.add(`${t.tier}/${c}`);
    for (let i = 0; i < workers; i++) {
      const w = new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
      w.onmessage = (e: MessageEvent<Response>) => this.receive(e.data);
      this.workers.push(w);
    }
  }

  exists = (n: Node) => this.exist.has(key(n));
  ready = (n: Node) => this.entries.has(key(n));
  get queued() {
    return this.inflight.size;
  }

  request(n: Node): void {
    const k = key(n);
    if (this.entries.has(k) || this.inflight.has(k) || this.failed.has(k) || !this.exist.has(k)) return;
    if (this.inflight.size >= this.workers.length * 2) return;
    const id = this.next++;
    this.inflight.add(k);
    this.pending.set(id, { node: n, done: () => this.inflight.delete(k) });
    const req: Request = {
      id,
      url: `${this.baseUrl}/r${n.tier}/${n.cx}_${n.cy}.chk`,
      tier: n.tier,
      pedKinds: this.manifest.ped_kinds,
    };
    this.workers[this.turn++ % this.workers.length]!.postMessage(req);
  }

  private receive(r: Response): void {
    const p = this.pending.get(r.id);
    if (!p) return;
    this.pending.delete(r.id);
    p.done();
    if ("error" in r) {
      console.warn("chunk failed", key(p.node), r.error);
      this.failed.add(key(p.node));
      return;
    }
    const group = this.build(r.meshes);
    const e: Entry = { node: p.node, meshes: r.meshes, group, bytes: r.meshes.bytes, used: performance.now() };
    this.entries.set(key(p.node), e);
    if (r.meshes.lines) r.meshes.lines.id.forEach((id, i) => this.links.set(id, { entry: e, i }));
    this.loadedBytes += e.bytes;
    this.onLoaded();
  }

  private build(c: ChunkMeshes): Group {
    const g = new Group();
    g.userData.key = key({ tier: c.tier, cx: Math.round(c.origin[0] / c.size), cy: Math.round(c.origin[1] / c.size) });
    g.position.set(c.origin[0] - this.manifest.origin[0], 0, -(c.origin[1] - this.manifest.origin[1]));
    for (const [kind, m] of [["ground", c.ground], ["roads", c.roads], ["peds", c.peds], ["buildings", c.buildings]] as const) {
      if (!m) continue;
      const mesh = new Mesh(geometry(m), kind === "ground" ? groundMaterial : material);
      mesh.userData.kind = kind;
      mesh.matrixAutoUpdate = false;
      if (this.provenance) mesh.geometry.setAttribute("color", mesh.geometry.userData.prov);
      g.add(mesh);
    }
    if (c.lamps) {
      const n = c.lamps.length / 3;
      const lamps = new InstancedMesh(lampGeo, lampMaterial, n);
      const m4 = new Matrix4();
      for (let i = 0; i < n; i++) lamps.setMatrixAt(i, m4.makeTranslation(c.lamps[3 * i]!, c.lamps[3 * i + 1]!, c.lamps[3 * i + 2]!));
      if (this.provenance) this.paintLamps(lamps, true);
      lamps.userData.kind = "lamps";
      lamps.frustumCulled = false;
      g.add(lamps);
    }
    if (c.controls) {
      const n = c.controls.kind.length;
      const inst = new InstancedMesh(poleGeo, new MeshLambertMaterial(), n);
      const m4 = new Matrix4();
      const col = new Color();
      for (let i = 0; i < n; i++) {
        const style = CONTROL_STYLE[this.manifest.control_kinds[c.controls.kind[i]!] ?? ""] ?? { h: 1, w: 0.5, color: 0x888888 };
        m4.makeScale(style.w, style.h, style.w).setPosition(
          c.controls.pos[3 * i]!,
          c.controls.pos[3 * i + 1]! + style.h / 2,
          c.controls.pos[3 * i + 2]!,
        );
        inst.setMatrixAt(i, m4);
        inst.setColorAt(i, col.setHex(style.color));
      }
      inst.frustumCulled = false;
      g.add(inst);
    }
    return g;
  }

  private paintLamps(l: InstancedMesh, on: boolean): void {
    const white = new Color(0xffffff);
    for (let i = 0; i < l.count; i++) l.setColorAt(i, on ? LAMP_PROV : white);
    if (l.instanceColor) l.instanceColor.needsUpdate = true;
  }

  /** Switch every loaded chunk between normal colours and the provenance colours. */
  setProvenance(on: boolean): void {
    this.provenance = on;
    for (const e of this.entries.values()) {
      e.group.traverse((o) => {
        if (o instanceof InstancedMesh && o.userData.kind === "lamps") this.paintLamps(o, on);
        else if (o instanceof Mesh && !(o instanceof InstancedMesh)) o.geometry.setAttribute("color", on ? o.geometry.userData.prov : o.geometry.userData.col);
      });
    }
  }

  /** Mark chunks drawn this frame and free the farthest unused ones when over budget. */
  touch(draw: Node[]): void {
    const now = performance.now();
    for (const n of draw) {
      const e = this.entries.get(key(n));
      if (e) e.used = now;
    }
    if (this.loadedBytes <= this.budgetBytes) return;
    const idle = [...this.entries.entries()].filter(([, e]) => e.used < now).sort((a, b) => a[1].used - b[1].used);
    for (const [k, e] of idle) {
      if (this.loadedBytes <= this.budgetBytes * 0.9) break;
      e.group.traverse((o) => {
        if (o instanceof Mesh || o instanceof InstancedMesh) o.geometry !== poleGeo && o.geometry !== lampGeo && o.geometry.dispose();
      });
      this.entries.delete(k);
      e.meshes.lines?.id.forEach((id) => this.links.delete(id));
      this.loadedBytes -= e.bytes;
    }
  }

  /** Polyline of a road link in a loaded finest-tier chunk, in chunk-local metres, plus the chunk origin. */
  locate = (linkId: number) => {
    const hit = this.links.get(linkId);
    const l = hit?.entry.meshes.lines;
    if (!hit || !l) return null;
    const [ox, oy] = hit.entry.meshes.origin;
    return { xy: l.xy, start: l.start[hit.i]!, count: l.count[hit.i]!, ox, oy, ground: (e: number, n: number) => this.groundAt(e, n) ?? 0 };
  };

  /** Ground height at UTM (e, n) from the finest loaded chunk there, or null if nothing covers it. */
  groundAt(e: number, n: number): number | null {
    for (let tier = 0; tier < SIZES.length; tier++) {
      const s = SIZES[tier]!;
      const c = this.entries.get(key({ tier, cx: Math.floor(e / s), cy: Math.floor(n / s) }));
      if (c) return sampleGrid(c.meshes.groundGrid, c.meshes.size, e - c.meshes.origin[0], n - c.meshes.origin[1]);
    }
    return null;
  }
}
