// Metre ruler: press R, click two points on the ground or a building; the distance shows next to the line.
import { BufferGeometry, Line, LineBasicMaterial, Mesh, MeshBasicMaterial, Raycaster, Scene, SphereGeometry, Vector2, Vector3, type Camera, type Object3D } from "three";

export function formatDistance(a: Vector3, b: Vector3): string {
  const flat = Math.hypot(b.x - a.x, b.z - a.z);
  const d = a.distanceTo(b);
  return `${d.toFixed(1)} m (${flat.toFixed(1)} m along the ground)`;
}

export class Ruler {
  active = false;
  private pts: Vector3[] = [];
  private marks: Mesh[] = [];
  private line: Line | null = null;
  private ray = new Raycaster();
  readonly label: HTMLDivElement;

  constructor(
    private scene: Scene,
    private camera: Camera,
    private targets: () => Object3D[],
    parent: HTMLElement,
  ) {
    this.label = document.createElement("div");
    this.label.className = "ruler-label";
    this.label.style.display = "none";
    parent.appendChild(this.label);
  }

  toggle(): void {
    this.active = !this.active;
    if (!this.active) this.clear();
  }

  clear(): void {
    this.pts = [];
    this.marks.forEach((m) => this.scene.remove(m));
    this.marks = [];
    if (this.line) this.scene.remove(this.line);
    this.line = null;
    this.label.style.display = "none";
  }

  click(ndc: Vector2): void {
    if (!this.active) return;
    if (this.pts.length >= 2) this.clear();
    this.ray.setFromCamera(ndc, this.camera);
    const hit = this.ray.intersectObjects(this.targets(), true)[0];
    if (!hit) return;
    this.pts.push(hit.point.clone());
    const mark = new Mesh(new SphereGeometry(1.2), new MeshBasicMaterial({ color: 0xffd400, depthTest: false }));
    mark.position.copy(hit.point);
    mark.renderOrder = 10;
    this.scene.add(mark);
    this.marks.push(mark);
    if (this.pts.length === 2) {
      this.line = new Line(new BufferGeometry().setFromPoints(this.pts), new LineBasicMaterial({ color: 0xffd400, depthTest: false }));
      this.line.renderOrder = 10;
      this.scene.add(this.line);
      this.label.textContent = formatDistance(this.pts[0]!, this.pts[1]!);
    }
  }

  /** Keep the label at the midpoint of the line. */
  update(width: number, height: number): void {
    if (this.pts.length !== 2) return;
    const mid = this.pts[0]!.clone().add(this.pts[1]!).multiplyScalar(0.5).project(this.camera);
    const visible = mid.z < 1 && Math.abs(mid.x) < 1 && Math.abs(mid.y) < 1;
    this.label.style.display = visible ? "block" : "none";
    this.label.style.left = `${((mid.x + 1) / 2) * width}px`;
    this.label.style.top = `${((1 - mid.y) / 2) * height}px`;
  }
}
