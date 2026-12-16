import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { resolveBakePath } from "../vite.config";

const root = resolve("/data/bake");

describe("bake server paths", () => {
  it("serves chunk, manifest and graph files inside the folder", () => {
    expect(resolveBakePath(root, "/bake/r0/1_2.chk")).toBe(resolve(root, "r0/1_2.chk"));
    expect(resolveBakePath(root, "/bake/manifest.json?x=1")).toBe(resolve(root, "manifest.json"));
  });

  it("refuses traversal, other file types and bad escapes", () => {
    expect(resolveBakePath(root, "/bake/../secret.json")).toBeNull();
    expect(resolveBakePath(root, "/bake/%2e%2e/secret.json")).toBeNull();
    expect(resolveBakePath(root, "/bake/r0/..%2f..%2fx.chk")).toBeNull();
    expect(resolveBakePath(root, "/bake/notes.txt")).toBeNull();
    expect(resolveBakePath(root, "/bake/%E0%A4%A")).toBeNull();
  });
});
