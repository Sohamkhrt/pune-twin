"""Stage 07: ground heights on a 10 m UTM grid, and deck and tunnel heights for road structures.

    python -m scripts.s07_terrain --area pilot --preview

Copernicus GLO-30 is a surface model (it includes buildings and trees), so cells under building
footprints and road corridors are lowered to bare ground interpolated from the cells around them.
Flyover and underpass heights are not read from the DEM: they come from OSM bridge, tunnel and layer
tags plus a clearance per layer step (config/terrain.toml, with per-way overrides).

Needs data/raw/dem (s00), data/<area>/roads (s03 step 5) and data/<area>/buildings (s06).

Output (data/<area>/terrain/):
    ground.tif          float32 bare-earth elevation (m above sea level), EPSG:32643, nodata -9999
    structures.parquet  one row per bridge, tunnel, elevated or underpass link with z at both ends
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from shapely import wkb
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, crs, geoparquet  # noqa: E402
from pune_twin import terrain as tr  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402

BAND_M = 10.0      # elevation band height in the preview
PREVIEW_CELL_M = 100.0


def read_inputs(base: Path):
    polys = [wkb.loads(r["geometry"]) for r in
             pq.read_table(base / "buildings" / "buildings.parquet", columns=["geometry"]).to_pylist()]
    links = [r for r in pq.read_table(
        base / "roads" / "links.parquet",
        columns=["link_id", "way_id", "bridge", "tunnel", "layer", "width_m", "internal", "geometry"]).to_pylist()]
    for l in links:
        l["geom"] = wkb.loads(l["geometry"])
    return polys, links


def structures(links: list[dict], ground: tr.Grid, d: dict) -> list[dict]:
    over = {int(k): float(v) for k, v in d.get("override", {}).items()}
    rows = []
    for l in links:
        kind = tr.structure_kind(l["bridge"], l["tunnel"], l["layer"])
        if kind is None:
            continue
        cl = over.get(l["way_id"], d["clearance_m"])
        pts = np.array([l["geom"].coords[0], l["geom"].coords[-1]])
        z = tr.structure_z(ground, pts, kind, l["layer"], cl)
        rows.append({"link_id": l["link_id"], "way_id": l["way_id"], "kind": kind, "layer": l["layer"],
                     "clearance_m": cl, "z_start": float(z[0]), "z_end": float(z[1]),
                     "src": "override" if l["way_id"] in over else "default", "geom": l["geom"]})
    return rows


def write_structures(out: Path, rows: list[dict], epsg: int) -> None:
    keys = [k for k in rows[0] if k != "geom"] if rows else []
    geoparquet.write(out / "structures.parquet", {k: [r[k] for r in rows] for k in keys},
                     [wkb.dumps(r["geom"]) for r in rows], epsg, ["LineString"])


def preview_terrain(page: Path, ground: tr.Grid, rows: list[dict], bbox: BBox, title: str, epsg: int) -> Path:
    step = max(1, int(PREVIEW_CELL_M / ground.transform.a))
    cells = []
    for r in range(0, ground.z.shape[0] - step + 1, step):
        for c in range(0, ground.z.shape[1] - step + 1, step):
            v = ground.z[r:r + step, c:c + step]
            v = v[v != tr.NODATA]
            if not len(v):
                continue
            x, y = ground.transform * (c, r + step)
            band = int(np.floor(v.mean() / BAND_M) * BAND_M)
            cells.append({"geometry": wkb.dumps(box(x, y, x + step * ground.transform.a, y + step * ground.transform.a)),
                          "ground m": round(float(v.mean()), 1), "band": f"{band} to {band + int(BAND_M)} m"})
    lines = [{"geometry": wkb.dumps(r["geom"]), "kind": r["kind"], "layer": r["layer"],
              "z start": round(r["z_start"], 1), "z end": round(r["z_end"], 1)} for r in rows]
    kinds = Counter(r["kind"] for r in rows)
    warnings = [f"{len(rows):,} structure links: " + ", ".join(f"{k} {v}" for k, v in kinds.items()),
                "Elevations are Copernicus GLO-30 lowered under buildings and roads; structure heights are "
                "OSM layer times a clearance default."]
    layers = [PreviewLayer("ground, 100 m cells", "fill", to_features(cells, epsg=epsg), color_by="band"),
              PreviewLayer("structures", "line", to_features(lines, epsg=epsg), color_by="kind")]
    return write_preview(page, title, layers, bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    out = base / "terrain"
    tiles = sorted((config.RAW_DIR / "dem").glob("cop30_*.tif"))
    if not tiles:
        sys.exit("No DEM tiles in data/raw/dem. Run: python -m scripts.s00_fetch")
    if not (base / "roads" / "links.parquet").exists() or not (base / "buildings" / "buildings.parquet").exists():
        sys.exit(f"{base} incomplete. Run: python -m scripts.s03_roads --area {args.area} --step 5, "
                 f"then python -m scripts.s06_buildings --area {args.area}")
    t0 = time.time()
    d = tr.load_defaults()
    e0, n0 = crs.lonlat_to_utm(bbox.min_lon, bbox.min_lat)
    e1, n1 = crs.lonlat_to_utm(bbox.max_lon, bbox.max_lat)
    tf, rows, cols = tr.grid_for((min(e0, e1), min(n0, n1), max(e0, e1), max(n0, n1)), d["res_m"], d["margin_m"])
    surface = tr.warp_dem(tiles, tf, rows, cols, cfg.epsg)
    polys, links = read_inputs(base)
    roads = [l for l in links if not l["tunnel"] and not l["internal"]]
    covered = tr.cover_mask(surface, polys, [l["geom"] for l in roads], [l["width_m"] / 2 for l in roads])
    ground = tr.bare_earth(surface, covered, d["fill_search_m"])
    known = ground.z != tr.NODATA
    lowered = (surface.z - ground.z)[known & covered & (surface.z != tr.NODATA)]
    out.mkdir(parents=True, exist_ok=True)
    tr.write_tif(out / "ground.tif", ground, cfg.epsg)
    st = structures(links, ground, d)
    write_structures(out, st, cfg.epsg)
    print(f"Grid {cols} x {rows} at {d['res_m']:.0f} m; ground {ground.z[known].min():.0f} to {ground.z[known].max():.0f} m; "
          f"{covered.mean():.0%} of cells under buildings or roads, mean lowering {lowered.mean() if len(lowered) else 0:.1f} m, "
          f"max {lowered.max() if len(lowered) else 0:.1f} m; {(~known).sum():,} cells without data")
    print(f"{len(st):,} structure links; {sum(np.isnan([r['z_start'] for r in st]))} without ground height")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")
    if args.preview:
        page = preview_terrain(base / "preview" / "21_terrain.html", ground, st, bbox, f"Terrain ({args.area})", cfg.epsg)
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
