import { describe as suite, expect, it } from "vitest";
import { describe } from "./inspect";
import type { Attrs } from "./mesh";

const names = {
  useClasses: ["residential_society", "residential", "commercial"],
  pedKinds: ["bridge", "crossing", "footway"],
  roadLanes: ["osm", "derived", "default"],
  buildingHeight: ["tag", "levels", "default"],
  walkway: ["mapped", "connector", "generated"],
};

const attrs: Attrs = {
  roads: { id: Float64Array.of(13000000000001), lanes: Uint8Array.of(2), speed: Float32Array.of(40), width: Float32Array.of(0), src: Uint8Array.of(2), flags: Uint8Array.of(1), lit: Uint8Array.of(50) },
  buildings: { id: Float64Array.of(42), h: Float32Array.of(9.6), use: Uint8Array.of(2), src: Uint8Array.of(1) },
  peds: { kind: Uint8Array.of(1), src: Uint8Array.of(2), width: Float32Array.of(3) },
};

suite("inspect", () => {
  it("describes a road with its guessed lane count", () => {
    const l = describe(attrs, { kind: "roads", feature: 0 }, names);
    expect(l[0]).toBe("Road link 13000000000001 (bridge)");
    expect(l[1]).toBe("lanes 2 - default: guessed (class default)");
    expect(l).toContain("width not set");
    expect(l).toContain("speed limit 40 km/h");
  });

  it("describes a building and a walkway", () => {
    expect(describe(attrs, { kind: "buildings", feature: 0 }, names)).toEqual([
      "Building 42",
      "height 9.6 m - levels: derived from the number of levels",
      "use commercial",
    ]);
    expect(describe(attrs, { kind: "peds", feature: 0 }, names)[0]).toBe("Walkway: crossing");
  });

  it("returns nothing for a missing feature or kind", () => {
    expect(describe(attrs, { kind: "roads", feature: 5 }, names)).toEqual([]);
    expect(describe({}, { kind: "buildings", feature: 0 }, names)).toEqual([]);
  });
});
