import { describe, expect, it } from "vitest";
import { pack, unpack } from "./chunk";
import { buildChunk, cleanGround, densify, GRID_N, groundMesh, NO_FEATURE, ribbons, sampleGrid } from "./mesh";

const flat = (h: number) => new Float32Array(GRID_N * GRID_N).fill(h);

describe("ground", () => {
  it("samples bilinearly and clamps", () => {
    const g = flat(0);
    for (let r = 0; r < GRID_N; r++) for (let c = 0; c < GRID_N; c++) g[r * GRID_N + c] = c; // height = column index
    expect(sampleGrid(g, 500, 0, 0)).toBe(0);
    expect(sampleGrid(g, 500, 250, 100)).toBeCloseTo(25, 5); // step 10 m: x = 250 is column 25
    expect(sampleGrid(g, 500, 9999, 0)).toBe(50);
    expect(sampleGrid(g, 500, -5, 0)).toBe(0);
  });

  it("fills NaN with the mean of the valid samples", () => {
    const g = flat(10);
    g[0] = NaN;
    expect(cleanGround(g)[0]).toBe(10);
    expect(cleanGround(flat(NaN))[5]).toBe(0);
  });

  it("builds a full grid mesh", () => {
    const m = groundMesh(flat(600), 500);
    expect(m.pos.length / 3).toBe(GRID_N * GRID_N + 4 * GRID_N); // plus skirt vertices
    expect(m.idx.length).toBe((GRID_N - 1) ** 2 * 6 + 4 * (GRID_N - 1) * 6);
    expect(m.pos[3 * (GRID_N * 3 + 2) + 2]).toBeCloseTo(-30, 5); // row 3 is 30 m north: z = -30
    expect(m.nor[1]).toBeCloseTo(1, 5);
  });

  it("adds the building height field to the vertices (R3)", () => {
    const hf = flat(0);
    hf[0] = 40;
    expect(groundMesh(flat(600), 500, hf).pos[1]).toBe(640);
  });
});

describe("ground sampling and densify", () => {
  it("matches the triangles the ground mesh draws, not a bilinear blend", () => {
    const g = flat(0);
    g[GRID_N + 1] = 10; // one raised vertex at row 1, column 1 (step 10 m: x 10, y 10)
    // inside cell (0,0): vertex (1,1) is the far corner, so the lower triangle is flat and the upper one slopes up to it
    expect(sampleGrid(g, 500, 4, 4)).toBe(0);
    expect(sampleGrid(g, 500, 8, 8)).toBeCloseTo(6, 5); // upper triangle: h11 only reaches the far corner
  });

  it("splits long segments", () => {
    const d = densify(new Float32Array([0, 0, 35, 0]), 0, 2, 10);
    expect(d.length / 2).toBe(5);
    expect(d[2]).toBeCloseTo(8.75, 5);
  });

  it("ribbons follow a ground bump between the original vertices", () => {
    const g = flat(0);
    g[GRID_N * 0 + 1] = 5; // bump at x = 10 on row 0
    const m = ribbons(new Float32Array([0, 0, 20, 0]), new Uint32Array([0]), new Uint32Array([2]), () => 2, () => [1, 1, 1], () => [1, 1, 1],
      (_i, x, y) => sampleGrid(g, 500, x, y), 10)!;
    expect(Math.max(...Array.from({ length: m.pos.length / 3 }, (_, i) => m.pos[3 * i + 1]!))).toBe(5);
  });
});

describe("features and lamps", () => {
  const road = {
    origin: { dtype: "f32", data: [369000, 2046000] },
    size: { dtype: "f32", data: [500] },
    ground: { dtype: "f32", data: Array.from(flat(600)) },
    rd_id: { dtype: "f32", data: [1, 2] }, // real files use i64; the reader only needs the length here
    rd_xy: { dtype: "f32", data: [0, 0, 100, 0, 0, 50, 100, 50] },
    rd_start: { dtype: "u32", data: [0, 2] },
    rd_count: { dtype: "u32", data: [2, 2] },
    rd_lanes: { dtype: "u8", data: [2, 2] },
    rd_width: { dtype: "f32", data: [0, 0] },
    rd_flags: { dtype: "u8", data: [0, 4] },
    rd_zs: { dtype: "f32", data: [NaN, NaN] },
    rd_ze: { dtype: "f32", data: [NaN, NaN] },
    rd_speed: { dtype: "f32", data: [40, 30] },
    rd_lit: { dtype: "u8", data: [100, 100] },
  };

  it("tags every road vertex with its feature and the ground with none", () => {
    const c = buildChunk(unpack(pack(road as never)), 0, []);
    expect(new Set(c.roads!.feat)).toEqual(new Set([0, 1]));
    expect(new Set(c.ground.feat)).toEqual(new Set([NO_FEATURE]));
  });

  it("places lamps every 25 m on a fully lit road, alternating sides, skipping minor roads and coarse tiers", () => {
    const c = buildChunk(unpack(pack(road as never)), 0, []);
    expect(c.lamps!.length / 3).toBe(4); // 12.5, 37.5, 62.5, 87.5 m along the 100 m road; the minor road gets none
    const xs = Array.from({ length: 4 }, (_, i) => c.lamps![3 * i]!);
    expect(xs.map((x) => +x.toFixed(1))).toEqual([12.5, 37.5, 62.5, 87.5]);
    const zs = Array.from({ length: 4 }, (_, i) => c.lamps![3 * i + 2]!);
    expect(Math.sign(zs[0]!)).not.toBe(Math.sign(zs[1]!)); // sides alternate
    expect(buildChunk(unpack(pack(road as never)), 1, []).lamps).toBeNull();
  });

  it("keeps copies of the attributes for the inspect panel", () => {
    const c = buildChunk(unpack(pack(road as never)), 0, []);
    expect(Array.from(c.attrs.roads!.lanes)).toEqual([2, 2]);
    expect(c.attrs.roads!.src[0]).toBe(2); // no source baked: treated as guessed
    expect(c.attrs.roads!.lit[1]).toBe(100);
  });
});

describe("ribbons on a cross slope", () => {
  it("each edge takes the ground height where it is", () => {
    const g = flat(0);
    for (let r = 0; r < GRID_N; r++) for (let c = 0; c < GRID_N; c++) g[r * GRID_N + c] = r; // rises 1 m per 10 m going north
    const m = ribbons(new Float32Array([100, 100, 200, 100]), new Uint32Array([0]), new Uint32Array([2]), () => 20, () => [1, 1, 1], () => [1, 1, 1],
      (_i, x, y) => sampleGrid(g, 500, x, y), 10)!;
    const ys = Array.from({ length: m.pos.length / 3 }, (_, i) => [m.pos[3 * i + 1]!, -m.pos[3 * i + 2]!]);
    for (const [h, north] of ys) expect(h).toBeCloseTo(north! / 10, 4); // 90 m edge is 9 m high, 110 m edge 11 m
  });
});

describe("ribbons", () => {
  it("makes a quad strip of the requested width", () => {
    const xy = new Float32Array([0, 0, 10, 0, 20, 0]);
    const m = ribbons(xy, new Uint32Array([0]), new Uint32Array([3]), () => 4, () => [1, 1, 1], () => [0, 1, 0], () => 5)!;
    expect(m.pos.length / 3).toBe(6);
    expect(m.idx.length).toBe(12);
    const zs = [0, 1, 2, 3, 4, 5].map((i) => m.pos[3 * i + 2]);
    expect(zs.map((z) => Math.abs(z!))).toEqual([2, 2, 2, 2, 2, 2]);
    expect(m.pos[1]).toBe(5);
  });

  it("skips one-point lines and returns null when nothing is left", () => {
    expect(ribbons(new Float32Array([0, 0]), new Uint32Array([0]), new Uint32Array([1]), () => 1, () => [0, 0, 0], () => [0, 0, 0], () => 0)).toBeNull();
  });
});

describe("buildChunk", () => {
  const sections = {
    origin: { dtype: "f32", data: [369000, 2046000] },
    size: { dtype: "f32", data: [500] },
    ground: { dtype: "f32", data: Array.from(flat(600)) },
    rd_xy: { dtype: "f32", data: [0, 0, 100, 0] },
    rd_start: { dtype: "u32", data: [0] },
    rd_count: { dtype: "u32", data: [2] },
    rd_lanes: { dtype: "u8", data: [2] },
    rd_width: { dtype: "f32", data: [0] },
    rd_flags: { dtype: "u8", data: [0] },
    rd_zs: { dtype: "f32", data: [NaN] },
    rd_ze: { dtype: "f32", data: [NaN] },
    bd_xy: { dtype: "f32", data: [10, 10, 30, 10, 30, 30, 10, 30] },
    bd_start: { dtype: "u32", data: [0] },
    bd_count: { dtype: "u32", data: [4] },
    bd_h: { dtype: "f32", data: [12] },
    bd_use: { dtype: "u8", data: [1] },
    bd_src: { dtype: "u8", data: [2] },
    rd_src: { dtype: "u8", data: [0] },
    ct_xy: { dtype: "f32", data: [50, 50] },
    ct_kind: { dtype: "u8", data: [0] },
  };

  it("builds roads on the ground, an extruded building and a control point", () => {
    const c = buildChunk(unpack(pack(sections)), 0, ["crossing"]);
    expect(c.origin).toEqual([369000, 2046000]);
    expect(c.roads!.pos[1]).toBeCloseTo(600.25, 3); // lane count 2 -> 6.6 m wide, draped 25 cm above ground
    expect(c.buildings!.pos.length / 3).toBe(4 * 4 + 4); // four wall quads and a four-corner roof
    expect(c.buildings!.idx.length).toBe(4 * 6 + 2 * 3);
    const top = Math.max(...Array.from({ length: c.buildings!.pos.length / 3 }, (_, i) => c.buildings!.pos[3 * i + 1]!));
    expect(top).toBe(612);
    expect(Array.from(c.controls!.pos)).toEqual([50, 600, -50]);
    expect(c.peds).toBeNull();
    expect(Array.from(c.roads!.prov.slice(0, 3)).map((v) => +v.toFixed(2))).toEqual([0.25, 0.75, 0.44]); // measured: green
    expect(c.buildings!.prov[0]).toBeCloseTo(0.88, 2); // default height: red
    expect(c.bytes).toBeGreaterThan(0);
  });

  it("uses a bridge deck height when the link has one", () => {
    const s = { ...sections, rd_flags: { dtype: "u8", data: [1] }, rd_zs: { dtype: "f32", data: [620] }, rd_ze: { dtype: "f32", data: [630] } };
    const c = buildChunk(unpack(pack(s)), 0, []);
    expect(c.roads!.pos[1]).toBe(620);
    expect(c.roads!.pos[c.roads!.pos.length - 2]).toBe(630); // last vertex, after the 100 m link is split into 10 m pieces
  });

  it("builds terrain only for an empty chunk", () => {
    const c = buildChunk(unpack(pack({ origin: sections.origin, size: sections.size, ground: sections.ground })), 3, []);
    expect(c.roads).toBeNull();
    expect(c.buildings).toBeNull();
    expect(c.tier).toBe(3);
  });
});
