import { describe, expect, it } from "vitest";
import { boxDistance, children, key, plan, type Node } from "./lod";

const all = () => true;

describe("lod", () => {
  it("children of a node tile it", () => {
    expect(children({ tier: 3, cx: 1, cy: 2 }).map(key)).toEqual(["2/2_4", "2/3_4", "2/2_5", "2/3_5"]);
    expect(children({ tier: 0, cx: 0, cy: 0 })).toEqual([]);
  });

  it("box distance is zero inside and Euclidean outside", () => {
    const n: Node = { tier: 0, cx: 1, cy: 1 }; // x 500..1000, y 500..1000
    expect(boxDistance(n, 700, 700)).toBe(0);
    expect(boxDistance(n, 1300, 1400)).toBe(500);
  });

  it("far camera draws only the root; near camera refines down to R0", () => {
    const roots: Node[] = [{ tier: 3, cx: 0, cy: 0 }];
    expect(plan(roots, 50000, 50000, 0, all, all, new Set()).draw.map((n) => n.tier)).toEqual([3]);
    const near = plan(roots, 100, 100, 0, all, all, new Set()).draw;
    expect(near.some((n) => n.tier === 0)).toBe(true);
    // leaves never overlap: total drawn area equals the root area
    const area = near.reduce((a, n) => a + (500 * 2 ** n.tier) ** 2, 0);
    expect(area).toBe(4000 * 4000);
  });

  it("keeps the parent until every child is loaded", () => {
    const roots: Node[] = [{ tier: 1, cx: 0, cy: 0 }];
    const ready = (n: Node) => n.tier === 1 || (n.cx === 0 && n.cy === 0);
    const p = plan(roots, 10, 10, 0, all, ready, new Set());
    expect(p.draw.map(key)).toEqual(["1/0_0"]);
    expect(p.want.length).toBe(5); // parent and its four children are requested
  });

  it("hysteresis: a split node stays split slightly beyond the split distance", () => {
    const roots: Node[] = [{ tier: 1, cx: 0, cy: 0 }];
    const split = new Set<string>();
    plan(roots, 1000 + 700, 500, 0, all, all, split); // distance 700 < 750: splits
    expect(split.has("1/0_0")).toBe(true);
    expect(plan(roots, 1000 + 800, 500, 0, all, all, split).draw.every((n) => n.tier === 0)).toBe(true); // 800 < 862
    expect(plan(roots, 1000 + 900, 500, 0, all, all, split).draw.map((n) => n.tier)).toEqual([1]); // merged
  });

  it("a camera high above a chunk is far from it", () => {
    expect(boxDistance({ tier: 0, cx: 0, cy: 0 }, 250, 250, 1200)).toBe(1200);
    const roots: Node[] = [{ tier: 3, cx: 0, cy: 0 }];
    expect(plan(roots, 100, 100, 9000, all, all, new Set()).draw.map((n) => n.tier)).toEqual([3]); // straight above: stays coarse
    expect(plan(roots, 100, 100, 50, all, all, new Set()).draw.some((n) => n.tier === 0)).toBe(true);
  });

  it("skips chunks that were never baked", () => {
    const roots: Node[] = [{ tier: 2, cx: 0, cy: 0 }];
    const exists = (n: Node) => n.tier === 2;
    expect(plan(roots, 10, 10, 0, exists, all, new Set()).draw.map(key)).toEqual(["2/0_0"]);
  });
});
