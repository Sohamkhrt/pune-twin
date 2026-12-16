// Turns a picked feature into the lines shown in the inspect panel. Pure, so it can be tested without a browser.
import type { Attrs } from "./mesh";

export interface Names {
  useClasses: string[];
  pedKinds: string[];
  roadLanes: string[];
  buildingHeight: string[];
  walkway: string[];
}

export type Pick = { kind: "roads" | "peds" | "buildings"; feature: number };

const SRC_NOTE: Record<string, string> = {
  osm: "measured (mapped in OSM)",
  tag: "measured (height tag in OSM)",
  mapped: "measured (mapped in OSM)",
  derived: "derived from other tags",
  levels: "derived from the number of levels",
  connector: "generated connector between mapped ways",
  default: "guessed (class default)",
  generated: "generated (no sidewalk mapped)",
};

const note = (names: string[], i: number) => {
  const n = names[i] ?? "default";
  return `${n}: ${SRC_NOTE[n] ?? n}`;
};

export function describe(a: Attrs, p: Pick, n: Names): string[] {
  const i = p.feature;
  if (p.kind === "roads" && a.roads) {
    const r = a.roads;
    if (i >= r.id.length) return [];
    const kind = r.flags[i]! & 2 ? "tunnel" : r.flags[i]! & 1 ? "bridge" : r.flags[i]! & 4 ? "minor road" : "road";
    return [
      `Road link ${r.id[i]} (${kind})`,
      `lanes ${r.lanes[i] || "unknown"} - ${note(n.roadLanes, r.src[i]!)}`,
      `speed limit ${r.speed[i] ? r.speed[i]!.toFixed(0) + " km/h" : "unknown"}`,
      `width ${r.width[i]! > 0 ? r.width[i]!.toFixed(1) + " m" : "not set"}`,
      `lighting ${r.lit[i]}% - inferred from road class and land use`,
    ];
  }
  if (p.kind === "buildings" && a.buildings) {
    const b = a.buildings;
    if (i >= b.id.length) return [];
    return [
      `Building ${b.id[i]}`,
      `height ${b.h[i]!.toFixed(1)} m - ${note(n.buildingHeight, b.src[i]!)}`,
      `use ${n.useClasses[b.use[i]!] ?? "other"}`,
    ];
  }
  if (p.kind === "peds" && a.peds) {
    const w = a.peds;
    if (i >= w.kind.length) return [];
    return [
      `Walkway: ${n.pedKinds[w.kind[i]!] ?? "path"}`,
      `source ${note(n.walkway, w.src[i]!)}`,
      `width ${w.width[i]!.toFixed(1)} m`,
    ];
  }
  return [];
}
