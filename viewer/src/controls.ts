// Free-fly and street-level camera. Scene frame: x east, y up, z = -north (metres from the scene origin).
import { PerspectiveCamera } from "three";

export type Mode = "fly" | "street";
export const EYE_M = 1.7;

export class Controls {
  mode: Mode = "fly";
  speed = 200; // m/s in fly mode; wheel changes it
  private keys = new Set<string>();
  private yaw = 0;
  private pitch = -0.6;
  private dragging = false;
  moved = false;

  constructor(
    private cam: PerspectiveCamera,
    el: HTMLElement,
    private groundAt: (x: number, z: number) => number | null,
  ) {
    window.addEventListener("keydown", (e) => {
      if (e.target instanceof HTMLInputElement) return;
      this.keys.add(e.code);
      if (e.code === "KeyG") this.toggle();
    });
    window.addEventListener("keyup", (e) => this.keys.delete(e.code));
    window.addEventListener("blur", () => this.keys.clear());
    el.addEventListener("pointerdown", (e) => {
      this.dragging = true;
      this.moved = false;
      el.setPointerCapture(e.pointerId);
    });
    el.addEventListener("pointerup", () => (this.dragging = false));
    el.addEventListener("pointermove", (e) => {
      if (!this.dragging) return;
      if (Math.abs(e.movementX) + Math.abs(e.movementY) > 1) this.moved = true;
      this.yaw -= e.movementX * 0.003;
      this.pitch = Math.max(-1.55, Math.min(1.55, this.pitch - e.movementY * 0.003));
    });
    el.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        this.speed = Math.max(2, Math.min(5000, this.speed * (e.deltaY < 0 ? 1.25 : 0.8)));
      },
      { passive: false },
    );
    this.apply();
  }

  lookAt(x: number, y: number, z: number, yaw: number, pitch: number): void {
    this.cam.position.set(x, y, z);
    this.yaw = yaw;
    this.pitch = pitch;
    this.apply();
  }

  toggle(): void {
    this.mode = this.mode === "fly" ? "street" : "fly";
    if (this.mode === "street") {
      this.pitch = Math.max(-0.2, Math.min(0.2, this.pitch));
      const g = this.groundAt(this.cam.position.x, this.cam.position.z);
      if (g !== null) this.cam.position.y = g + EYE_M;
    }
  }

  private apply(): void {
    this.cam.rotation.set(this.pitch, this.yaw, 0, "YXZ");
  }

  update(dt: number): void {
    const k = this.keys;
    const fast = k.has("ShiftLeft") || k.has("ShiftRight");
    const v = this.mode === "street" ? (fast ? 6 : 1.6) : this.speed * (fast ? 5 : 1);
    const f = (k.has("KeyW") || k.has("ArrowUp") ? 1 : 0) - (k.has("KeyS") || k.has("ArrowDown") ? 1 : 0);
    const r = (k.has("KeyD") || k.has("ArrowRight") ? 1 : 0) - (k.has("KeyA") || k.has("ArrowLeft") ? 1 : 0);
    const u = (k.has("KeyE") ? 1 : 0) - (k.has("KeyQ") ? 1 : 0);
    const sin = Math.sin(this.yaw);
    const cos = Math.cos(this.yaw);
    // Forward follows the view in fly mode; walking stays on the ground plane.
    const fx = -sin * (this.mode === "fly" ? Math.cos(this.pitch) : 1);
    const fz = -cos * (this.mode === "fly" ? Math.cos(this.pitch) : 1);
    const fy = this.mode === "fly" ? Math.sin(this.pitch) : 0;
    const p = this.cam.position;
    p.x += (fx * f + cos * r) * v * dt;
    p.z += (fz * f - sin * r) * v * dt;
    p.y += (fy * f + (this.mode === "fly" ? u : 0)) * v * dt;
    const g = this.groundAt(p.x, p.z);
    if (g !== null) p.y = this.mode === "street" ? g + EYE_M : Math.max(p.y, g + 2);
    this.apply();
  }
}
