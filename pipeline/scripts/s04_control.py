"""Stage 04: traffic controls on the s03 road network.

    python -m scripts.s04_control --area pilot --step 1 --preview

Steps (run up to --step):
    1  attach mapped signals, crossings, speed breakers, stop/give-way, level crossings, tolls
    2  infer signals at major junctions with none mapped
    3  default phase plan for every signal controller
    4  (with --report) coverage per 2 km cell

Needs data/<area>/roads from `s03_roads --step 5` and data/<area>/stage from s01.

Output (data/<area>/control/):
    controls.parquet       one row per control per affected link (Point)
    signals.parquet        one row per signal controller (Point)
    signal_phases.parquet  one row per phase of each controller
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.csv  # noqa: F401 - pa.csv
import pyarrow.parquet as pq
from shapely import ops, wkb
from shapely.geometry import LineString, Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, geoparquet  # noqa: E402
from pune_twin import control as ctl  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402
from scripts.s03_roads import area_polygon  # noqa: E402

STEPS = {1: "11_controls", 2: "12_signals_inferred", 3: "13_phases", 4: "14_control_coverage"}
LINK_COLS = ["link_id", "way_id", "seg", "dir", "from_node", "to_node", "length_grid_m",
             "length_ground_m", "highway", "is_minor", "lanes", "roundabout", "from_junction",
             "to_junction", "internal", "name", "geometry"]


def read_inputs(base: Path, area):
    roads, stage = base / "roads", base / "stage"
    links = [ctl.CLink(**{k: r[k] for k in LINK_COLS if k != "geometry"},
                       coords=list(wkb.loads(r["geometry"]).coords))
             for r in pq.read_table(roads / "links.parquet", columns=LINK_COLS).to_pylist()]
    junction_of = {r["node_id"]: r["junction_id"] for r in
                   pq.read_table(roads / "nodes.parquet", columns=["node_id", "junction_id"]).to_pylist()}
    jt = pq.read_table(roads / "junctions.parquet", columns=["junction_id", "geometry"]).to_pylist()
    centroids = {}
    for r in jt:
        p = wkb.loads(r["geometry"]).centroid
        centroids[r["junction_id"]] = (p.x, p.y)
    way_nodes = {r["osm_id"]: set(r["node_ids"]) for r in
                 pq.read_table(stage / "roads.parquet", columns=["osm_id", "node_ids"]).to_pylist()}
    nodes = []
    for r in pq.read_table(stage / "control.parquet").to_pylist():
        p = wkb.loads(r["geometry"])
        if not area.contains(p):
            continue
        nodes.append({"osm_id": r["osm_id"], "tags": json.loads(r["tags"]), "x": p.x, "y": p.y})
    return links, junction_of, centroids, way_nodes, nodes


def write_controls(out: Path, cs: list[ctl.Control], epsg: int) -> None:
    geoparquet.write(out / "controls.parquet", {
        "control_id": pa.array([c.control_id for c in cs], pa.int64()),
        "kind": [c.kind for c in cs],
        "subtype": [c.subtype for c in cs],
        "link_id": pa.array([c.link_id for c in cs], pa.int64()),
        "offset_m": [c.offset_m for c in cs],
        "junction_id": pa.array([c.junction_id for c in cs], pa.int64()),
        "src": [c.src for c in cs],
        "tags": [json.dumps(c.tags, ensure_ascii=False) for c in cs],
    }, [wkb.dumps(Point(c.x, c.y)) for c in cs], epsg, ["Point"])


def write_signals(out: Path, ks: list[ctl.Controller], epsg: int) -> None:
    geoparquet.write(out / "signals.parquet", {
        "controller_id": pa.array([k.controller_id for k in ks], pa.int64()),
        "junction_id": pa.array([k.junction_id for k in ks], pa.int64()),
        "src": [k.src for k in ks],
        "phases": [len(k.phases) for k in ks],
        "cycle_s": [k.cycle_s for k in ks],
    }, [wkb.dumps(Point(k.x, k.y)) for k in ks], epsg, ["Point"])
    rows = [{"controller_id": k.controller_id, **p, "src": "default"} for k in ks for p in k.phases]
    pq.write_table(pa.Table.from_pylist(rows, schema=pa.schema([
        ("controller_id", pa.int64()), ("phase", pa.int32()), ("start_s", pa.int32()),
        ("green_s", pa.int32()), ("amber_s", pa.int32()), ("all_red_s", pa.int32()),
        ("approach_links", pa.list_(pa.int64())), ("src", pa.string())])),
        out / "signal_phases.parquet", compression="zstd")


def tick(c: ctl.Control, by_id: dict[int, ctl.CLink], half_m: float = 6.0) -> bytes:
    """Short piece of the link around the control, offset to the left (traffic side)."""
    g = LineString(by_id[c.link_id].coords)
    d = c.offset_m / by_id[c.link_id].scale
    seg = g.interpolate(max(0.0, d - half_m)), g.interpolate(min(g.length, d + half_m))
    line = LineString([seg[0], seg[1]]) if seg[0].distance(seg[1]) > 0 else LineString([seg[0], seg[0]])
    try:
        line = line.offset_curve(2.0)
    except Exception:  # noqa: BLE001 - zero-length piece
        pass
    return wkb.dumps(line)


def preview_step1(page: Path, cs, un, links, bbox: BBox, title: str) -> Path:
    by_id = {l.link_id: l for l in links}
    seen, pts = set(), []
    for c in cs:
        if c.control_id not in seen:
            seen.add(c.control_id)
            pts.append({"geometry": wkb.dumps(Point(c.x, c.y)), "kind": c.kind, "subtype": c.subtype,
                        "src": c.src, "osm_id": c.control_id})
    ticks = [{"geometry": tick(c, by_id), "kind": c.kind, "link_id": c.link_id,
              "offset_m": round(c.offset_m, 1), "src": c.src} for c in cs]
    lost = [{"geometry": wkb.dumps(Point(u["x"], u["y"])), "kind": u["kind"], "osm_id": u["osm_id"]}
            for u in un]
    n = Counter(p["kind"] for p in pts)
    warnings = [", ".join(f"{k} {v}" for k, v in sorted(n.items())),
                f"{sum(p['src'] == 'snapped' for p in pts)} nodes snapped (on no road way, within "
                f"{ctl.SNAP_M:.0f} m of a main road)",
                f"{len(un)} control nodes in the area not attached (layer 'not attached')"]
    sig = [c for c in cs if c.kind == "signal"]
    warnings.append(f"signals: {len({c.junction_id for c in sig if c.junction_id})} junctions, "
                    f"{len({c.control_id for c in sig if c.junction_id is None})} mid-block nodes")
    layers = [
        PreviewLayer("controls", "point", to_features(pts), color_by="kind"),
        PreviewLayer("attached link pieces (per direction)", "line", to_features(ticks),
                     color_by="kind", legend=False),
        PreviewLayer("not attached", "point", to_features(lost), color_by="kind", legend=False),
        PreviewLayer("road network", "line", to_features(_main(links)), visible=False,
                     group="previous step"),
    ]
    return write_preview(page, title, layers, bbox, warnings)


def _main(links):
    return [{"geometry": wkb.dumps(LineString(l.coords)), "highway": l.highway, "link_id": l.link_id}
            for l in links if not l.is_minor and l.dir == 1]


def preview_step2(page: Path, ks: list[ctl.Controller], links, bbox: BBox, title: str) -> Path:
    j = [k for k in ks if k.junction_id is not None]
    pts = [{"geometry": wkb.dumps(Point(k.x, k.y)), "src": k.src, "junction_id": k.junction_id}
           for k in j]
    n = Counter(k.src for k in j)
    warnings = [f"{n['osm']} mapped + {n['inferred']} inferred signalised junctions "
                f"({n['inferred'] / max(1, len(j)):.0%} inferred)",
                "Inferred = two differently named trunk/primary/secondary roads meet (3+ major arms), no roundabout or motorway, no signal mapped."]
    layers = [PreviewLayer("signalised junctions", "point", to_features(pts), color_by="src"),
              PreviewLayer("road network", "line", to_features(_main(links)), color_by="highway",
                           legend=False, group="previous step")]
    return write_preview(page, title, layers, bbox, warnings)


def preview_step3(page: Path, ks: list[ctl.Controller], links, bbox: BBox, title: str) -> Path:
    by_id = {l.link_id: l for l in links}
    arms = []
    for k in ks:
        for p in k.phases:
            for lid in p["approach_links"]:
                g = LineString(by_id[lid].coords)
                arms.append({"geometry": _tail(g),
                    "phase": f"phase {p['phase']}", "controller": k.controller_id,
                    "cycle_s": k.cycle_s, "green_s": p["green_s"], "start_s": p["start_s"], "src": k.src})
    cyc = Counter(k.cycle_s for k in ks)
    warnings = [f"{len(ks)} controllers; cycles " + ", ".join(f"{c} s x{v}" for c, v in sorted(cyc.items())),
                "Approach colour = phase (opposing approaches share a phase). Timings are defaults."]
    layers = [PreviewLayer("approaches by phase", "line", to_features(arms), color_by="phase", arrows=True),
              PreviewLayer("controllers", "point", to_features(
                  [{"geometry": wkb.dumps(Point(k.x, k.y)), "src": k.src, "cycle_s": k.cycle_s,
                    "phases": len(k.phases)} for k in ks]), color_by="src", legend=False)]
    return write_preview(page, title, layers, bbox, warnings, base="sat")


def _tail(g: LineString, m: float = ctl.SIGNAL_REACH_M) -> bytes:
    return wkb.dumps(ops.substring(g, max(0.0, g.length - m), g.length))


def coverage(cs: list[ctl.Control], ks: list[ctl.Controller], cell_m: float = 2000.0) -> list[dict]:
    acc = defaultdict(Counter)
    seen = set()
    for c in cs:
        if (c.kind, c.control_id) in seen or c.kind == "signal":
            continue
        seen.add((c.kind, c.control_id))
        acc[(math.floor(c.x / cell_m), math.floor(c.y / cell_m))][c.kind] += 1
    for k in ks:
        if k.junction_id is not None:
            acc[(math.floor(k.x / cell_m), math.floor(k.y / cell_m))]["sig_" + k.src] += 1
    rows = []
    for (cx, cy), n in sorted(acc.items()):
        s = n["sig_osm"] + n["sig_inferred"]
        rows.append({"cell_x": cx, "cell_y": cy, "signal_junctions": s,
                     "share_inferred": n["sig_inferred"] / s if s else 0.0,
                     "crossings": n["crossing"], "calming": n["calming"],
                     "geom": box(cx * cell_m, cy * cell_m, (cx + 1) * cell_m, (cy + 1) * cell_m)})
    return rows


def preview_report(page: Path, cells: list[dict], bbox: BBox, title: str) -> Path:
    def bucket(c):
        if not c["signal_junctions"]:
            return "no signals"
        v = c["share_inferred"]
        return "0-25% inferred" if v < .25 else "25-50% inferred" if v < .5 else "50-75% inferred" \
            if v < .75 else "75-100% inferred"
    feats = [{**{k: v for k, v in c.items() if k != "geom"}, "share": bucket(c),
              "geometry": wkb.dumps(c["geom"])} for c in cells]
    return write_preview(page, title, [PreviewLayer("2 km cells", "fill", to_features(feats),
                                                    color_by="share")], bbox,
                         ["Share of signalised junctions whose signal is inferred, per 2 km cell."])


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--step", type=int, choices=[1, 2, 3], default=3)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--report", action="store_true", help="coverage.csv/.parquet; page shows the report")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    if args.report and args.step < 3:
        ap.error("--report needs --step 3")
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    out = base / "control"
    if not (base / "roads" / "junctions.parquet").exists():
        sys.exit(f"{base / 'roads'} incomplete. Run: python -m scripts.s03_roads --area {args.area} --step 5")

    t0 = time.time()
    links, junction_of, centroids, way_nodes, nodes = read_inputs(base, area_polygon(bbox))
    junction_ids = set(centroids)
    cs, un = ctl.attach(nodes, links, way_nodes, junction_of, junction_ids)
    print(f"Step 1: {len(nodes):,} control nodes -> {len(cs):,} link controls, {len(un):,} not attached")

    if args.step >= 2:
        signalled = {c.junction_id for c in cs if c.kind == "signal" and c.junction_id is not None}
        inferred = ctl.infer_signals(links, junction_ids, signalled)
        cs += inferred
        print(f"Step 2: {len(signalled):,} mapped signalised junctions, "
              f"{len({c.junction_id for c in inferred}):,} inferred")
    ks = []
    if args.step >= 3:
        ks = ctl.controllers(cs, links, centroids)
        print(f"Step 3: {len(ks):,} signal controllers, {sum(len(k.phases) for k in ks):,} phases")

    write_controls(out, cs, cfg.epsg)
    for name in ["signals.parquet", "signal_phases.parquet"] * (not ks) + \
            ["coverage.parquet", "coverage.csv"] * (not args.report):
        (out / name).unlink(missing_ok=True)   # stale output of an earlier, deeper run
    if ks:
        write_signals(out, ks, cfg.epsg)
    cells = None
    if args.report:
        cells = coverage(cs, ks)
    if cells:
        geoparquet.write(out / "coverage.parquet",
                         {k: [c[k] for c in cells] for k in cells[0] if k != "geom"},
                         [wkb.dumps(c["geom"]) for c in cells], cfg.epsg, ["Polygon"])
        pa.csv.write_csv(pa.Table.from_pylist([{k: v for k, v in c.items() if k != "geom"} for c in cells]),
                         out / "coverage.csv")
        print(f"Report: {len(cells):,} cells -> {out / 'coverage.csv'}")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")

    if args.preview:
        pv = base / "preview"
        name = f"Step {args.step}"
        if cells is not None:
            page = preview_report(pv / f"{STEPS[4]}.html", cells, bbox, f"Inferred signals ({args.area})")
        elif args.step == 1:
            page = preview_step1(pv / f"{STEPS[1]}.html", cs, un, links, bbox,
                                 f"{name}: traffic controls on links ({args.area})")
        elif args.step == 2:
            page = preview_step2(pv / f"{STEPS[2]}.html", ctl.controllers(cs, links, centroids), links,
                                 bbox, f"{name}: mapped and inferred signals ({args.area})")
        else:
            page = preview_step3(pv / f"{STEPS[3]}.html", ks, links, bbox,
                                 f"{name}: default signal phases ({args.area})")
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
