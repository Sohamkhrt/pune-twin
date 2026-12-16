// Quadtree level of detail over the R0..R3 chunks (500 m, 1 km, 2 km, 4 km; each parent is 2x2 children).
// A node splits into its children when the camera is close; merging back needs a little more distance
// (hysteresis) so chunks do not flicker at a boundary.

export interface Node {
  tier: number;
  cx: number;
  cy: number;
}

export const SIZES = [500, 1000, 2000, 4000];
/** Camera distance below which a node of tier t splits into tier t-1 (index = parent tier). */
export const SPLIT_M = [0, 750, 3000, 8000];
export const HYSTERESIS = 1.15;

export const key = (n: Node) => `${n.tier}/${n.cx}_${n.cy}`;

export function children(n: Node): Node[] {
  if (n.tier === 0) return [];
  return [0, 1, 2, 3].map((i) => ({ tier: n.tier - 1, cx: n.cx * 2 + (i & 1), cy: n.cy * 2 + (i >> 1) }));
}

/** Distance from the camera to a chunk's box; `h` is the camera height above the ground (the box is at ground level). */
export function boxDistance(n: Node, x: number, y: number, h = 0): number {
  const s = SIZES[n.tier]!;
  const dx = Math.max(n.cx * s - x, 0, x - (n.cx + 1) * s);
  const dy = Math.max(n.cy * s - y, 0, y - (n.cy + 1) * s);
  return Math.hypot(dx, dy, h);
}

export interface Plan {
  draw: Node[]; // chunks to show now
  want: Node[]; // chunks to load, nearest first
}

/**
 * Pick the chunks to draw for a camera at (x, y) in UTM metres, `h` metres above the ground.
 * `exists` says which chunks were baked; `ready` which are loaded; `split` holds nodes already split
 * (for hysteresis; updated in place).
 */
export function plan(
  roots: Node[],
  x: number,
  y: number,
  h: number,
  exists: (n: Node) => boolean,
  ready: (n: Node) => boolean,
  split: Set<string>,
): Plan {
  const draw: Node[] = [];
  const want = new Map<string, { n: Node; d: number }>();
  const visit = (n: Node): void => {
    if (!exists(n)) return;
    const d = boxDistance(n, x, y, h);
    const k = key(n);
    const limit = SPLIT_M[n.tier]! * (split.has(k) ? HYSTERESIS : 1);
    const kids = children(n).filter(exists);
    const wantSplit = n.tier > 0 && d < limit && kids.length > 0;
    want.set(k, { n, d });
    if (!wantSplit) {
      split.delete(k);
      if (ready(n)) draw.push(n);
      return;
    }
    // Children are shown only when all of them are loaded; until then keep the parent so there is no hole.
    const all = kids.every(ready);
    kids.forEach((c) => want.set(key(c), { n: c, d: boxDistance(c, x, y, h) }));
    if (all) {
      split.add(k);
      kids.forEach(visit);
    } else if (ready(n)) {
      draw.push(n);
    }
  };
  roots.forEach(visit);
  return { draw, want: [...want.values()].sort((a, b) => a.d - b.d).map((w) => w.n) };
}
