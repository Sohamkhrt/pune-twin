"""Stage 06: building heights, land-use class and nearest walk and drive access.

    python -m scripts.s06_buildings --area pilot --preview [--report]

Height: height tag, else building:levels x 3.2 m + roof, else a default by type and area.
Use class: the building's own tags, else the smallest landuse/amenity polygon holding its centroid.
Access: nearest ped node (walk_node) and nearest road link (drive_link_id, offset along it).
Every guessed value says so in height_src and use_src. Defaults: config/building_defaults.toml.

Needs data/<area>/stage (s01), data/<area>/roads (s03 step 5) and data/<area>/peds (s05).

Output (data/<area>/buildings/):
    buildings.parquet  one row per building footprint
    report.parquet/.csv  with --report: per 2 km cell, share of guessed heights and unclassified use
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import shapely
from shapely import wkb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import buildings as bl  # noqa: E402
from pune_twin import config, geoparquet  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402
from pune_twin.report_grid import cell_box, cell_key, remove_cells, write_cells  # noqa: E402

PREVIEW_MAX = 8000   # polygons in the preview page; the largest footprints are kept


def read_inputs(base: Path, area_geom):
    stage = base / "stage"
    rows = []
    for r in pq.read_table(stage / "buildings.parquet").to_pylist():
        g = wkb.loads(r["geometry"])
        if g.is_valid and not g.is_empty and area_geom.intersects(g):
            rows.append({"osm_id": r["osm_id"], "tags": json.loads(r["tags"]), "geom": g})
    lu, lu_use = [], []
    for r in pq.read_table(stage / "landuse.parquet").to_pylist():
        tags = json.loads(r["tags"])
        use = bl._landuse_use(tags)
        g = wkb.loads(r["geometry"])
        if use and g.geom_type in ("Polygon", "MultiPolygon") and g.is_valid:
            lu.append(g)
            lu_use.append(use)
    nodes = pq.read_table(base / "peds" / "ped_nodes.parquet", columns=["node_id", "geometry"]).to_pylist()
    links = [r for r in pq.read_table(base / "roads" / "links.parquet",
                                      columns=["link_id", "length_grid_m", "length_ground_m", "internal", "geometry"]
                                      ).to_pylist() if not r["internal"]]
    return rows, lu, lu_use, nodes, links


def build(rows, lu, lu_use, nodes, links, d) -> list[dict]:
    geoms = np.array([r["geom"] for r in rows], dtype=object)
    areas = shapely.area(geoms)
    cents = shapely.centroid(geoms)
    landuse = bl.landuse_for(cents, lu, lu_use)
    node_pts = [wkb.loads(n["geometry"]) for n in nodes]
    link_geoms = [wkb.loads(l["geometry"]) for l in links]
    wi, wd = bl.snap_nearest(geoms, node_pts, d["snap_walk_m"])
    di, dd = bl.snap_nearest(geoms, link_geoms, d["snap_drive_m"])
    out = []
    for k, r in enumerate(rows):
        h, hsrc, levels = bl.height(r["tags"], float(areas[k]), d)
        use, usrc = bl.classify(r["tags"], float(areas[k]), landuse[k])
        row = {"osm_id": r["osm_id"], "height_m": round(h, 2), "height_src": hsrc,
               "levels": levels if levels is not None else float("nan"), "use_class": use, "use_src": usrc,
               "area_m2": round(float(areas[k]), 1),
               "walk_node": nodes[wi[k]]["node_id"] if wi[k] >= 0 else -1,
               "walk_dist_m": round(float(wd[k]), 1) if wi[k] >= 0 else float("nan"),
               "drive_link_id": -1, "drive_offset_m": float("nan"), "drive_dist_m": float("nan"),
               "geom": r["geom"]}
        if di[k] >= 0:
            l, lg = links[di[k]], link_geoms[di[k]]
            row["drive_link_id"] = l["link_id"]
            row["drive_dist_m"] = round(float(dd[k]), 1)
            row["drive_offset_m"] = round(lg.project(cents[k]) * l["length_ground_m"] / max(l["length_grid_m"], 1e-9), 1)
        out.append(row)
    return out


def write_buildings(out: Path, rows: list[dict], epsg: int) -> None:
    keys = [k for k in rows[0] if k != "geom"] if rows else []
    types = sorted({r["geom"].geom_type for r in rows}) or ["Polygon"]
    geoparquet.write(out / "buildings.parquet", {k: [r[k] for r in rows] for k in keys},
                     [wkb.dumps(r["geom"]) for r in rows], epsg, types)


def coverage(rows: list[dict]) -> list[dict]:
    acc: dict[tuple[int, int], Counter] = defaultdict(Counter)
    for r in rows:
        c = acc[cell_key(*r["geom"].centroid.coords[0])]
        c["n"] += 1
        c["guessed_height"] += r["height_src"] == "default"
        c["unclassified"] += r["use_class"] == "other"
        c["no_walk"] += r["walk_node"] < 0
        c["no_drive"] += r["drive_link_id"] < 0
    return [{"cell_x": k[0], "cell_y": k[1], "buildings": c["n"],
             "share_guessed_height": c["guessed_height"] / c["n"], "share_unclassified": c["unclassified"] / c["n"],
             "share_no_walk": c["no_walk"] / c["n"], "share_no_drive": c["no_drive"] / c["n"],
             "geom": cell_box(k)} for k, c in sorted(acc.items())]


def preview_buildings(page: Path, rows: list[dict], bbox: BBox, title: str, epsg: int) -> Path:
    keep = sorted(rows, key=lambda r: -r["area_m2"])[:PREVIEW_MAX]
    feats = [{"geometry": wkb.dumps(r["geom"]), "use": r["use_class"], "height m": r["height_m"],
              "height from": r["height_src"], "use from": r["use_src"]} for r in keep]
    uses = Counter(r["use_class"] for r in rows)
    warnings = [f"{len(rows):,} buildings; page shows the {len(keep):,} largest. "
                f"Use classes: " + ", ".join(f"{k} {v:,}" for k, v in uses.most_common(6)),
                f"{sum(r['height_src'] == 'default' for r in rows) / max(len(rows), 1):.0%} of heights are defaults."]
    return write_preview(page, title, [PreviewLayer("buildings by use", "fill", to_features(feats, epsg=epsg),
                                                    color_by="use")], bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--report", action="store_true", help="report.csv/.parquet per 2 km cell")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    out = base / "buildings"
    if not (base / "peds" / "ped_nodes.parquet").exists() or not (base / "roads" / "links.parquet").exists():
        sys.exit(f"{base} incomplete. Run: python -m scripts.s03_roads --area {args.area} --step 5, "
                 f"then python -m scripts.s05_peds --area {args.area}")
    from scripts.s03_roads import area_polygon
    t0 = time.time()
    d = bl.load_defaults()
    rows, lu, lu_use, nodes, links = read_inputs(base, area_polygon(bbox))
    result = build(rows, lu, lu_use, nodes, links, d)
    out.mkdir(parents=True, exist_ok=True)
    write_buildings(out, result, cfg.epsg)
    srcs = Counter(r["height_src"] for r in result)
    print(f"{len(result):,} buildings; heights {dict(srcs)}; "
          f"unclassified {sum(r['use_class'] == 'other' for r in result):,}; "
          f"no walk access {sum(r['walk_node'] < 0 for r in result):,}; "
          f"no drive access {sum(r['drive_link_id'] < 0 for r in result):,}")
    cells = coverage(result) if args.report else None
    if cells:
        write_cells(out, "report", cells, cfg.epsg)
        print(f"Report: {len(cells):,} cells -> {out / 'report.csv'}")
    else:
        remove_cells(out, "report")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")
    if args.preview:
        page = preview_buildings(base / "preview" / "20_buildings.html", result, bbox,
                                 f"Buildings ({args.area})", cfg.epsg)
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
