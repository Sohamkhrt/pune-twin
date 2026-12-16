import { AmbientLight, Color, DirectionalLight, Fog, HemisphereLight, PerspectiveCamera, Scene, Vector2, WebGLRenderer } from "three";
import { Controls } from "./controls";
import { plan, SIZES, type Node } from "./lod";
import { Ruler } from "./ruler";
import { Store, type Manifest } from "./store";

const BASE = "/bake";
const SKY = 0xa9c4dd;

async function start(): Promise<void> {
  const hud = document.getElementById("hud")!;
  const manifest: Manifest = await (await fetch(`${BASE}/manifest.json`)).json();
  const [E0, N0] = manifest.origin;

  const renderer = new WebGLRenderer({ antialias: true, logarithmicDepthBuffer: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  document.getElementById("app")!.appendChild(renderer.domElement);
  const scene = new Scene();
  scene.background = new Color(SKY);
  scene.fog = new Fog(SKY, 6000, 40000);
  scene.add(new HemisphereLight(0xffffff, 0x556655, 1.6), new AmbientLight(0xffffff, 0.3));
  const sun = new DirectionalLight(0xfff2dd, 1.8);
  sun.position.set(-3000, 6000, 2000);
  scene.add(sun);
  const camera = new PerspectiveCamera(60, 1, 0.5, 80000);

  const top = manifest.tiers[3]!;
  const roots: Node[] = top.chunks.map((c) => {
    const [cx, cy] = c.split("_").map(Number);
    return { tier: 3, cx: cx!, cy: cy! };
  });
  const store = new Store(manifest, BASE, () => (dirty = true));
  let dirty = true;

  let pendingAgl: number | null = null;
  let startMode: string | null = null;
  const controls = new Controls(camera, renderer.domElement, (x, z) => store.groundAt(x + E0, -z + N0));
  const cx = roots.reduce((a, n) => a + (n.cx + 0.5) * SIZES[3]!, 0) / roots.length - E0;
  const cy = roots.reduce((a, n) => a + (n.cy + 0.5) * SIZES[3]!, 0) / roots.length - N0;
  controls.lookAt(cx, 2500, -cy + 1500, 0, -0.7);
  // ?e=<easting>&n=<northing>&agl=<m above ground>&yaw=<deg, 0 = north>&pitch=<deg> starts at a given view (handy for bookmarks and screenshots)
  const q = new URLSearchParams(location.search);
  if (q.has("e") && q.has("n")) {
    controls.lookAt(
      Number(q.get("e")) - E0,
      3000,
      -(Number(q.get("n")) - N0),
      (-Number(q.get("yaw") ?? 0) * Math.PI) / 180,
      (Number(q.get("pitch") ?? -35) * Math.PI) / 180,
    );
    pendingAgl = Number(q.get("agl") ?? 600);
    startMode = q.get("mode");
    if (q.get("prov") === "1") store.setProvenance(true);
  }

  const visible = new Map<string, Node>();
  const ruler = new Ruler(scene, camera, () => [...visible.keys()].map((k) => store.entries.get(k)!.group), document.body);
  const split = new Set<string>();
  const shown = new Set<string>();

  const resize = () => {
    renderer.setSize(innerWidth, innerHeight);
    camera.aspect = innerWidth / innerHeight;
    camera.updateProjectionMatrix();
  };
  window.addEventListener("resize", resize);
  resize();

  window.addEventListener("keydown", (e) => {
    if (e.code === "KeyR") ruler.toggle();
    if (e.code === "KeyP") store.setProvenance(!store.provenance);
    if (e.code === "Escape") ruler.clear();
  });
  renderer.domElement.addEventListener("pointerup", (e) => {
    if (!controls.moved) ruler.click(new Vector2((e.clientX / innerWidth) * 2 - 1, -(e.clientY / innerHeight) * 2 + 1));
  });

  let last = performance.now();
  let frames = 0;
  let fps = 0;
  let fpsAt = last;
  const frame = (now: number) => {
    requestAnimationFrame(frame);
    const dt = Math.min((now - last) / 1000, 0.1);
    last = now;
    controls.update(dt);
    if (pendingAgl !== null) {
      const g0 = store.groundAt(camera.position.x + E0, -camera.position.z + N0);
      if (g0 !== null) {
        camera.position.y = g0 + pendingAgl;
        pendingAgl = null;
        if (startMode === "street") controls.toggle();
      }
    }
    const e = camera.position.x + E0;
    const n = -camera.position.z + N0;
    const p = plan(roots, e, n, store.exists, store.ready, split);
    p.want.slice(0, 24).forEach((w) => store.request(w));
    store.touch(p.draw);
    const keys = new Set(p.draw.map((d) => `${d.tier}/${d.cx}_${d.cy}`));
    for (const k of shown) {
      if (!keys.has(k)) {
        const ent = store.entries.get(k);
        if (ent) scene.remove(ent.group);
        shown.delete(k);
        visible.delete(k);
      }
    }
    for (const d of p.draw) {
      const k = `${d.tier}/${d.cx}_${d.cy}`;
      if (!shown.has(k)) {
        scene.add(store.entries.get(k)!.group);
        shown.add(k);
        visible.set(k, d);
      }
    }
    ruler.update(innerWidth, innerHeight);
    renderer.render(scene, camera);
    frames++;
    if (now - fpsAt > 500) {
      fps = (frames * 1000) / (now - fpsAt);
      frames = 0;
      fpsAt = now;
      const per = [0, 1, 2, 3].map((t) => p.draw.filter((d) => d.tier === t).length);
      const g = store.groundAt(e, n);
      hud.textContent =
        `${fps.toFixed(0)} fps | ${controls.mode} | E ${e.toFixed(0)} N ${n.toFixed(0)} | alt ${(camera.position.y - (g ?? 0)).toFixed(0)} m\n` +
        `chunks R0 ${per[0]} R1 ${per[1]} R2 ${per[2]} R3 ${per[3]} | ${(store.loadedBytes / 1e6).toFixed(0)} MB | loading ${store.queued}\n` +
        `WASD move, drag look, wheel speed, Shift fast, Q/E down/up, G street/fly, R ruler (click two points), Esc clear\n` +
        `P provenance: green measured, amber derived, red guessed or default${store.provenance ? " (ON)" : ""}`;
    }
    void dirty;
  };
  requestAnimationFrame(frame);
}

start().catch((err) => {
  document.getElementById("hud")!.textContent = `Could not start: ${err}`;
});
