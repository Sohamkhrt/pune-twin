"""Stage 05: pedestrian graph from mapped footways plus generated sidewalks and crossings.

    python -m scripts.s05_peds --area pilot --step 1 --preview

Steps (run up to --step):
    1  mapped footways, paths, steps, crossings, bridges, subways, elevators, noded into a graph
    2  generated sidewalks beside road kerbs that have none mapped
    3  crossing ends joined to walkways; generated crossings at signalised junctions
    4  small components joined to the main one, dead ends flagged (with --report: coverage per 2 km cell)

Needs data/<area>/roads (s03 step 5), data/<area>/control (s04 step 3) and data/<area>/stage (s01).

Output (data/<area>/peds/):
    ped_edges.parquet   one row per edge (LineString)
    ped_nodes.parquet   one row per node (Point), with component and dead_end after step 4
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.csv  # noqa: F401 - pa.csv
import pyarrow.parquet as pq
from shapely import wkb
from shapely.geometry import LineString, Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, crs, geoparquet, peds  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402
from scripts.s03_roads import area_polygon  # noqa: E402

STEPS = {1: "15_peds_mapped", 2: "16_peds_generated", 3: "17_peds_joined", 4: "18_peds_connected"}
ARM_M = 15.0
CELL_M = 2000.0


def read_inputs(base: Path, area):
    import json
    stage, roads, control = base / "stage", base / "roads", base / "control"
    ways = []
    for r in pq.read_table(stage / "peds.parquet").to_pylist():
        g = wkb.loads(r["geometry"])
        if g.geom_type == "LineString" and area.intersects(g):
            ways.append({"osm_id": r["osm_id"], "tags": json.loads(r["tags"]), "coords": list(g.coords)})
    road_ways = {}
    for r in pq.read_table(stage / "roads.parquet", columns=["osm_id", "tags"]).to_pylist():
        tags = json.loads(r["tags"])
        road_ways[r["osm_id"]] = {"highway": tags.get("highway"), "tags": tags}
    kerbs = [{"way_id": r["way_id"], "seg": r["seg"], "side": r["side"], "coords": list(wkb.loads(r["geometry"]).coords)}
             for r in pq.read_table(roads / "kerbs.parquet").to_pylist()]
    links = pq.read_table(roads / "links.parquet", columns=["link_id", "way_id", "to_junction", "geometry"]).to_pylist()
    signals = [{"junction_id": r["junction_id"]} for r in
               pq.read_table(control / "signals.parquet", columns=["junction_id"]).to_pylist()
               if r["junction_id"] is not None]
    arms: dict[int, list[dict]] = defaultdict(list)
    seen = set()
    for r in links:
        j = r["to_junction"]
        if j is None or (j, r["way_id"]) in seen:
            continue
        seen.add((j, r["way_id"]))
        line = wkb.loads(r["geometry"])
        if line.length < ARM_M:
            continue
        a, b = line.coords[-1], line.interpolate(line.length - ARM_M)
        arms[j].append({"link_id": r["link_id"], "x0": a[0], "y0": a[1], "x1": b.x, "y1": b.y})
    return ways, road_ways, kerbs, signals, arms


def write_graph(out: Path, g: peds.Graph, info: dict | None, epsg: int) -> None:
    comp = info["components"] if info else {}
    ends = info["dead_ends"] if info else set()
    geoparquet.write(out / "ped_edges.parquet", {
        "edge_id": pa.array([e.edge_id for e in g.edges], pa.int64()),
        "from_node": pa.array([e.from_node for e in g.edges], pa.int64()),
        "to_node": pa.array([e.to_node for e in g.edges], pa.int64()),
        "kind": [e.kind for e in g.edges],
        "src": [e.src for e in g.edges],
        "osm_id": pa.array([e.osm_id for e in g.edges], pa.int64()),
        "road_link_id": pa.array([e.road_link_id for e in g.edges], pa.int64()),
        "layer": pa.array([e.layer for e in g.edges], pa.int32()),
        "width_m": [e.width_m for e in g.edges],
        "length_ground_m": [e.length_ground_m for e in g.edges],
        "step_free": pa.array([e.step_free for e in g.edges], pa.bool_()),
        "signalised": pa.array([e.signalised for e in g.edges], pa.bool_()),
    }, [wkb.dumps(LineString(e.coords)) for e in g.edges], epsg, ["LineString"])
    ids = list(g.nodes)
    geoparquet.write(out / "ped_nodes.parquet", {
        "node_id": pa.array(ids, pa.int64()),
        "component": pa.array([comp.get(n, 0) for n in ids], pa.int32()),
        "dead_end": pa.array([n in ends for n in ids], pa.bool_()),
    }, [wkb.dumps(Point(g.nodes[n])) for n in ids], epsg, ["Point"])


def coverage(g: peds.Graph, info: dict) -> list[dict]:
    """Per 2 km cell: mapped and generated walkway length, dead ends, stranded components."""
    acc: dict[tuple[int, int], dict] = {}

    def cell(x, y):
        key = (math.floor(x / CELL_M), math.floor(y / CELL_M))
        return acc.setdefault(key, {"cell_x": key[0], "cell_y": key[1], "mapped_m": 0.0, "generated_m": 0.0,
                                    "dead_ends": 0, "stranded": 0})
    for e in g.edges:
        m = e.coords[len(e.coords) // 2]
        cell(*m)["generated_m" if e.src == "generated" else "mapped_m"] += e.length_ground_m
    for n in info["dead_ends"]:
        cell(*g.nodes[n])["dead_ends"] += 1
    for s in info["stranded"]:
        cell(s["x"], s["y"])["stranded"] += 1
    out = []
    for key, c in sorted(acc.items()):
        total = c["mapped_m"] + c["generated_m"]
        out.append({**c, "share_generated": c["generated_m"] / total if total else 0.0,
                    "geom": box(key[0] * CELL_M, key[1] * CELL_M, (key[0] + 1) * CELL_M, (key[1] + 1) * CELL_M)})
    return out


def edge_rows(g: peds.Graph) -> list[dict]:
    return [{"kind": e.kind, "src": e.src, "step_free": e.step_free, "signalised": e.signalised,
             "geometry": wkb.dumps(LineString(e.coords))} for e in g.edges]


def preview_graph(page: Path, g: peds.Graph, info: dict | None, bbox: BBox, title: str) -> Path:
    layers = [PreviewLayer("walkways by source", "line", to_features(edge_rows(g)), color_by="src")]
    layers.append(PreviewLayer("walkways by kind", "line", to_features(edge_rows(g)), color_by="kind",
                               visible=False))
    warnings = []
    if info:
        pts = [{"what": "dead end", "geometry": wkb.dumps(Point(g.nodes[n]))} for n in info["dead_ends"]]
        pts += [{"what": "stranded component", "geometry": wkb.dumps(Point(s["x"], s["y"]))}
                for s in info["stranded"]]
        layers.append(PreviewLayer("dead ends and stranded parts", "point", to_features(pts), color_by="what"))
        if info["stranded"]:
            warnings.append(f"{len(info['stranded'])} walkway pieces could not be joined to the main network.")
    return write_preview(page, title, layers, bbox, warnings)


def preview_report(page: Path, cells: list[dict], bbox: BBox, title: str) -> Path:
    def bucket(c):
        v = c["share_generated"]
        return "0-25% generated" if v < .25 else "25-50% generated" if v < .5 else "50-75% generated" \
            if v < .75 else "75-100% generated"
    feats = [{**{k: v for k, v in c.items() if k != "geom"}, "share": bucket(c), "geometry": wkb.dumps(c["geom"])}
             for c in cells]
    return write_preview(page, title, [PreviewLayer("2 km cells", "fill", to_features(feats), color_by="share")],
                         bbox, ["Share of walkway length that is generated rather than mapped, per 2 km cell."])


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--step", type=int, choices=[1, 2, 3, 4], default=4)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--report", action="store_true", help="report.csv/.parquet; page shows the report")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    if args.report and args.step < 4:
        ap.error("--report needs --step 4")
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    out = base / "peds"
    if not (base / "roads" / "kerbs.parquet").exists() or not (base / "control" / "signals.parquet").exists():
        sys.exit(f"{base} incomplete. Run: python -m scripts.s03_roads --area {args.area} --step 5, "
                 f"then python -m scripts.s04_control --area {args.area} --step 3")

    t0 = time.time()
    defaults = peds.load_ped_defaults()
    ways, road_ways, kerbs, signals, arms = read_inputs(base, area_polygon(bbox))
    scale = crs.scale_factor((bbox.min_lon + bbox.max_lon) / 2, (bbox.min_lat + bbox.max_lat) / 2)
    g = peds.build_mapped(ways, scale, defaults["walk_width_m"])
    print(f"Step 1: {len(ways):,} mapped ways -> {len(g.edges):,} edges, {len(g.nodes):,} nodes")
    info = None
    if args.step >= 2:
        n = peds.generate_sidewalks(g, kerbs, road_ways, defaults)
        print(f"Step 2: {n:,} generated sidewalks")
    if args.step >= 3:
        j = peds.join_crossings(g)
        n = peds.generate_crossings(g, signals, arms)
        print(f"Step 3: {j:,} crossing joins, {n:,} generated crossings")
    if args.step >= 4:
        info = peds.connect(g, barriers=[k["coords"] for k in kerbs])
        print(f"Step 4: {info['joined']:,} components joined, {len(info['stranded']):,} stranded, "
              f"{len(info['dead_ends']):,} dead ends")

    write_graph(out, g, info, cfg.epsg)
    cells = coverage(g, info) if args.report else None
    if not cells:
        for name in ("report.parquet", "report.csv"):
            (out / name).unlink(missing_ok=True)   # stale output of an earlier run
    if cells:
        geoparquet.write(out / "report.parquet", {k: [c[k] for c in cells] for k in cells[0] if k != "geom"},
                         [wkb.dumps(c["geom"]) for c in cells], cfg.epsg, ["Polygon"])
        pa.csv.write_csv(pa.Table.from_pylist([{k: v for k, v in c.items() if k != "geom"} for c in cells]),
                         out / "report.csv")
        print(f"Report: {len(cells):,} cells -> {out / 'report.csv'}")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")

    if args.preview:
        pv = base / "preview"
        if cells is not None:
            page = preview_report(pv / "19_peds_report.html", cells, bbox, f"Generated walkways ({args.area})")
        else:
            page = preview_graph(pv / f"{STEPS[args.step]}.html", g, info, bbox,
                                 f"Step {args.step}: pedestrian graph ({args.area})")
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
