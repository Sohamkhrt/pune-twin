"""Stage 03: build the directed road network from the staged OSM roads.

    python -m scripts.s03_roads --area pilot --step 1 --preview

Steps (run up to --step):
    1  split ways at junctions into directed links, cut at the area edge
    2  lanes, speed, width and structure per link, defaults from config/road_defaults.toml
    3  turn restrictions as banned link-to-link movements
    4  merge nearby junction nodes into chowks, junction polygons, links cut back to them
    5  lane centrelines, kerb lines and stop lines

Output (data/<area>/roads/):
    nodes.parquet   link end nodes: junctions, way ends, area-edge cut points (Point)
    links.parquet   one row per direction of travel per way segment (LineString)
    turn_bans.parquet  banned movements: from_link, via_node or via_links, to_link (Point)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from shapely import wkb
from shapely import ops
from shapely.geometry import LineString, Point, Polygon

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, geoparquet  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.crs import lonlat_to_utm  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402
from pune_twin.roads import attrs, junctions, lanes  # noqa: E402
from pune_twin.roads.report import coverage  # noqa: E402
from pune_twin.roads.bans import Ban, build_bans  # noqa: E402
from pune_twin.roads.model import Link, NodeInfo, read_roads  # noqa: E402
from pune_twin.roads.topology import build_links  # noqa: E402

STEPS = {1: "01_links", 2: "02_attrs", 3: "03_bans", 4: "04_junctions", 5: "05_lanes"}
# files written only by the given step and later
LATER_OUTPUTS = {2: ["coverage.parquet", "coverage.csv"], 3: ["turn_bans.parquet"],
                 4: ["junctions.parquet"], 5: ["lanes.parquet", "kerbs.parquet", "stoplines.parquet"]}


def area_polygon(b: BBox, n: int = 20) -> Polygon:
    """The lon/lat box as a polygon in EPSG:32643, edges densified so they stay true."""
    ring = []
    for i in range(n):
        ring.append((b.min_lon + (b.max_lon - b.min_lon) * i / n, b.min_lat))
    for i in range(n):
        ring.append((b.max_lon, b.min_lat + (b.max_lat - b.min_lat) * i / n))
    for i in range(n):
        ring.append((b.max_lon - (b.max_lon - b.min_lon) * i / n, b.max_lat))
    for i in range(n):
        ring.append((b.min_lon, b.max_lat - (b.max_lat - b.min_lat) * i / n))
    return Polygon([lonlat_to_utm(lon, lat) for lon, lat in ring])


def link_rows(links: list[Link], link_attrs: list[dict] | None = None) -> dict[str, list]:
    rows = {
        "link_id": [l.link_id for l in links], "way_id": [l.way_id for l in links],
        "seg": [l.seg for l in links], "dir": [l.dir for l in links],
        "from_node": [l.from_node for l in links], "to_node": [l.to_node for l in links],
        "length_grid_m": [l.length_grid_m for l in links],
        "length_ground_m": [l.length_ground_m for l in links],
        "is_minor": [l.is_minor for l in links],
        "highway": [l.tags.get("highway") for l in links],
        "name": [l.tags.get("name") for l in links],
    }
    if link_attrs:
        for k in link_attrs[0]:
            if k not in rows:
                rows[k] = [a[k] for a in link_attrs]
    return rows


def write_network(out: Path, links: list[Link], nodes: dict[int, NodeInfo], epsg: int,
                  link_attrs: list[dict] | None = None, clusters: dict[int, int] | None = None,
                  link_extra: dict[str, list] | None = None) -> None:
    ns = list(nodes.values())
    node_cols = {
        "node_id": pa.array([n.node_id for n in ns], pa.int64()),
        "degree": [n.degree for n in ns], "is_junction": [n.is_junction for n in ns],
        "is_boundary": [n.is_boundary for n in ns],
    }
    if clusters is not None:
        node_cols["junction_id"] = pa.array([clusters[n.node_id] for n in ns], pa.int64())
    geoparquet.write(out / "nodes.parquet", node_cols,
                     [wkb.dumps(Point(n.x, n.y)) for n in ns], epsg, ["Point"])
    rows = link_rows(links, link_attrs)
    if link_extra:
        rows.update({
            "from_junction": pa.array(link_extra["from_junction"], pa.int64()),
            "to_junction": pa.array(link_extra["to_junction"], pa.int64()),
            "internal": link_extra["internal"],
            "geometry_trimmed": pa.array(link_extra["geometry_trimmed"], pa.binary()),
        })
    geoparquet.write(out / "links.parquet", rows,
                     [wkb.dumps(LineString(l.coords)) for l in links], epsg, ["LineString"])


def preview_step1(page: Path, links: list[Link], nodes: dict[int, NodeInfo], stage_dir: Path,
                  bbox: BBox, title: str) -> Path:
    rows = link_rows(links)
    feats = [{**{k: rows[k][i] for k in rows}, "geometry": wkb.dumps(LineString(l.coords)),
              "shade": str((l.link_id // 2) % 8)} for i, l in enumerate(links)]
    special = [n for n in nodes.values() if n.is_junction or n.is_boundary]
    pts = [{"geometry": wkb.dumps(Point(n.x, n.y)), "node_id": n.node_id, "degree": n.degree,
            "kind": "area edge cut" if n.is_boundary else "junction"} for n in special]
    staged = [{"geometry": r["geometry"], "osm_id": r["osm_id"], "highway": json.loads(r["tags"]).get("highway")}
              for r in pq.read_table(stage_dir / "roads.parquet").to_pylist()]
    per_seg = Counter((l.way_id, l.seg) for l in links)
    segs, one_way = len(per_seg), sum(1 for c in per_seg.values() if c == 1)
    layers = [
        PreviewLayer("links", "line", to_features(feats), color_by="shade", arrows=True, legend=False),
        PreviewLayer("junctions and area edge cuts", "point", to_features(pts), color_by="kind"),
        PreviewLayer("staged roads", "line", to_features(staged), visible=False, group="previous step"),
    ]
    warnings = [
        f"{len(links):,} directed links on {segs:,} road segments; "
        f"{one_way:,} segments are one-way.",
        "Each direction is drawn on its own side (left-hand traffic); zoom in past 15 for arrows.",
        "Neighbouring segments get different shades, so a colour change marks a split.",
    ]
    return write_preview(page, title, layers, bbox, warnings)


def preview_step2(page: Path, links: list[Link], link_attrs: list[dict], bbox: BBox, title: str) -> Path:
    rows = link_rows(links, link_attrs)
    keys = [k for k in rows if k not in ("seg", "dir", "length_grid_m")]
    main_f, minor_f, warn_rows = [], [], []
    for i, l in enumerate(links):
        f = {k: rows[k][i] for k in keys}
        f["length_ground_m"] = round(f["length_ground_m"], 1)
        f["guessed"] = "default" in (f["src_lanes"], f["src_speed_kmh"], f["src_width_m"])
        f["geometry"] = wkb.dumps(LineString(l.coords))
        (minor_f if l.is_minor else main_f).append(f)
        if f["width_warning"] and l.dir == 1:
            warn_rows.append(f)
    total = len(links)
    guessed = sum(1 for f in main_f + minor_f if f["guessed"])
    by_src = Counter(a["src_lanes"] for a in link_attrs)
    warnings = [
        f"{guessed:,} of {total:,} links ({guessed / total:.0%}) use at least one default value (dashed).",
        f"Lane counts: {by_src['osm']:,} from OSM, {by_src['derived']:,} derived, {by_src['default']:,} default.",
        f"{len(warn_rows):,} roads have a width tag more than 30 % off lanes x lane width "
        "(the tag is used; click to compare).",
    ]
    for f in sorted(warn_rows, key=lambda f: -f["width_m"])[:15]:
        warnings.append(f"Width: {f['name'] or 'way ' + str(f['way_id'])}: tag {f['width_m']:g} m, "
                        f"{f['lanes']} lane(s) each way at {f['lane_width_m']:g} m")
    unknown = attrs.unknown_speeds()
    if unknown:
        warnings.append("Speed limits not understood (class default used): " + ", ".join(unknown[:20]))
    layers = [
        PreviewLayer("links, coloured by lanes per direction", "line", to_features(main_f),
                     color_by="lanes", dashed_if="guessed", arrows=True),
        PreviewLayer("minor links (service, track)", "line", to_features(minor_f),
                     color_by="lanes", dashed_if="guessed", arrows=True, legend=False),
    ]
    return write_preview(page, title, layers, bbox, warnings)


BAN_ARM_M = 30.0


def ban_point(b: Ban, link_by_id: dict[int, Link]) -> Point:
    if b.via_links:
        return Point(link_by_id[b.via_links[0]].coords[0])
    return Point(link_by_id[b.from_link].coords[-1])


def write_bans(out: Path, bans: list[Ban], link_by_id: dict[int, Link], epsg: int,
               clusters: dict[int, int] | None = None) -> None:
    cols = {
        "relation_id": [b.relation_id for b in bans], "kind": [b.kind for b in bans],
        "from_link": pa.array([b.from_link for b in bans], pa.int64()),
        "via_node": pa.array([b.via_node for b in bans], pa.int64()),
        "via_links": pa.array([b.via_links for b in bans], pa.list_(pa.int64())),
        "to_link": pa.array([b.to_link for b in bans], pa.int64()),
        "exceptions": pa.array([b.exceptions for b in bans], pa.list_(pa.string())),
    }
    if clusters is not None:
        cols["via_junction"] = pa.array(
            [clusters[b.via_node if b.via_node is not None else link_by_id[b.via_links[0]].from_node]
             for b in bans], pa.int64())
    geoparquet.write(out / "turn_bans.parquet", cols,
                     [wkb.dumps(ban_point(b, link_by_id)) for b in bans], epsg, ["Point"])


def write_junctions(out: Path, polys: dict, clusters: dict[int, int], epsg: int) -> None:
    size = Counter(clusters.values())
    ids = sorted(polys)
    geoparquet.write(out / "junctions.parquet", {
        "junction_id": pa.array(ids, pa.int64()), "nodes": [size[j] for j in ids],
        "area_m2": [round(polys[j].area, 1) for j in ids],
    }, [wkb.dumps(polys[j]) for j in ids], epsg, ["Polygon"])


def preview_step4(page: Path, links: list[Link], extra: dict[str, list], polys: dict,
                  clusters: dict[int, int], bbox: BBox, title: str) -> Path:
    size = Counter(clusters.values())
    jf = [{"geometry": wkb.dumps(p), "junction_id": j, "nodes": size[j],
           "kind": "chowk (merged nodes)" if size[j] > 1 else "single node",
           "area_m2": round(p.area, 1)} for j, p in polys.items()]
    roads, internal, seen = [], [], set()
    for i, l in enumerate(links):
        if (l.way_id, l.seg) in seen:
            continue  # one drawing per road segment, either direction
        seen.add((l.way_id, l.seg))
        f = {"link_id": l.link_id, "name": l.tags.get("name"), "highway": l.tags.get("highway"),
             "from_junction": extra["from_junction"][i], "to_junction": extra["to_junction"][i]}
        if extra["internal"][i]:
            internal.append({**f, "internal_flag": True, "geometry": wkb.dumps(LineString(l.coords))})
        elif extra["geometry_trimmed"][i] is not None:
            roads.append({**f, "geometry": extra["geometry_trimmed"][i]})
    big = sorted((f for f in jf if f["nodes"] > 1), key=lambda f: -f["nodes"])
    warnings = [
        f"{len(polys):,} junction shapes; {len(big):,} chowks merged from 2 or more nodes "
        f"(merge distance from config/region.toml).",
        f"{len(internal):,} short internal links inside chowks (dotted, grey) are skipped "
        "when routing between junctions.",
        "Roads are drawn cut back to the junction edges; toggle 'road centrelines' to compare.",
    ]
    layers = [
        PreviewLayer("junction shapes", "fill", to_features(jf), color_by="kind"),
        PreviewLayer("roads cut back to junctions", "line", to_features(roads), color_by="highway", legend=False),
        PreviewLayer("internal links inside chowks", "line", to_features(internal), dashed_if="internal_flag"),
        PreviewLayer("road centrelines", "line",
                     to_features([{"geometry": wkb.dumps(LineString(l.coords)), "link_id": l.link_id}
                                  for l in links if l.dir == 1]), visible=False, group="previous step"),
    ]
    return write_preview(page, title, layers, bbox, warnings)


def ban_path(b: Ban, link_by_id: dict[int, Link]) -> LineString:
    """The banned movement: the last 30 m of the approach, any via links, the first 30 m out."""
    fl, tl = LineString(link_by_id[b.from_link].coords), LineString(link_by_id[b.to_link].coords)
    parts = [ops.substring(fl, max(0.0, fl.length - BAN_ARM_M), fl.length)]
    parts += [LineString(link_by_id[v].coords) for v in b.via_links]
    parts.append(ops.substring(tl, 0.0, min(BAN_ARM_M, tl.length)))
    coords = []
    for p in parts:
        coords.extend(p.coords)
    return LineString(coords)


def preview_step3(page: Path, bans: list[Ban], warnings: list[str], link_by_id: dict[int, Link],
                  bbox: BBox, title: str) -> Path:
    def name(lid: int) -> str:
        l = link_by_id[lid]
        return l.tags.get("name") or f"{l.tags.get('highway', 'road')} (way {l.way_id})"

    paths, points, seen = [], [], set()
    for b in bans:
        info = {"relation_id": b.relation_id, "kind": b.kind, "from": name(b.from_link),
                "to": name(b.to_link), "via": "road" if b.via_links else "junction"}
        paths.append({**info, "geometry": wkb.dumps(ban_path(b, link_by_id))})
        if b.relation_id not in seen:
            seen.add(b.relation_id)
            points.append({**info, "geometry": wkb.dumps(ban_point(b, link_by_id))})
    outside = [w for w in warnings if "outside this area" in w]
    other = [w for w in warnings if w not in outside]
    msgs = [f"{len(seen):,} restrictions became {len(bans):,} banned movements "
            "(an 'only' restriction bans every other exit).",
            f"{len(outside):,} restrictions are outside this area and were skipped.",
            f"{len(other):,} restrictions could not be matched to the road network:"] + other[:40]
    main_links = [{"geometry": wkb.dumps(LineString(l.coords)), "name": l.tags.get("name"),
                   "highway": l.tags.get("highway"), "link_id": l.link_id}
                  for l in link_by_id.values() if not l.is_minor and l.dir == 1]
    layers = [
        PreviewLayer("banned movements (30 m in, 30 m out)", "line", to_features(paths), color_by="kind",
                     arrows=True),
        PreviewLayer("restriction locations", "point", to_features(points), color_by="kind", legend=False),
        PreviewLayer("road network", "line", to_features(main_links), visible=False, group="previous step"),
    ]
    return write_preview(page, title, layers, bbox, msgs)


def build_markings(links: list[Link], link_attrs: list[dict], extra: dict[str, list],
                   polys: dict) -> dict[str, list[dict]]:
    """Lane centrelines, kerbs and stop lines as row dicts with a shapely `geom`."""
    per_seg = Counter((l.way_id, l.seg) for l in links)
    seg_lanes = Counter()   # lanes in both directions; the split need not be even
    for l, a in zip(links, link_attrs):
        seg_lanes[(l.way_id, l.seg)] += a["lanes"]
    out: dict[str, list[dict]] = {"lanes": [], "kerbs": [], "stoplines": []}
    kerbed = set()
    for i, l in enumerate(links):
        t = extra["geometry_trimmed"][i]
        if t is None:
            continue
        geom, a = wkb.loads(t), link_attrs[i]
        oneway = per_seg[(l.way_id, l.seg)] == 1
        total = seg_lanes[(l.way_id, l.seg)]
        for k, lane in enumerate(lanes.lane_centrelines(geom, a["lanes"], a["lane_width_m"], oneway, total)):
            out["lanes"].append({"link_id": l.link_id, "lane_index": k, "is_minor": l.is_minor, "geom": lane})
        if (l.way_id, l.seg) not in kerbed:
            kerbed.add((l.way_id, l.seg))
            for side, kerb in zip(("left", "right"), lanes.kerbs(geom, a["width_m"])):
                out["kerbs"].append({"way_id": l.way_id, "seg": l.seg, "side": side, "is_minor": l.is_minor,
                                     "geom": kerb})
        j = extra["to_junction"][i]
        s = lanes.stop_line(geom, a["lanes"], a["lane_width_m"], oneway, polys.get(j), total)
        if s is not None:
            out["stoplines"].append({"link_id": l.link_id, "junction_id": j, "is_minor": l.is_minor, "geom": s})
    return out


def write_markings(out: Path, marks: dict[str, list[dict]], epsg: int) -> None:
    for name, rows in marks.items():
        cols = {k: [r[k] for r in rows] for k in (rows[0] if rows else {}) if k != "geom"}
        geoparquet.write(out / f"{name}.parquet", cols, [r["geom"].wkb for r in rows], epsg, ["LineString"])


def preview_step5(page: Path, marks: dict[str, list[dict]], polys: dict, bbox: BBox, title: str) -> Path:
    def feats(rows):
        return to_features([{**{k: v for k, v in r.items() if k not in ("geom", "is_minor")},
                             "geometry": r["geom"].wkb} for r in rows if not r["is_minor"]])
    jf = to_features([{"geometry": wkb.dumps(p), "junction_id": j} for j, p in polys.items()])
    n = {k: sum(1 for r in v if not r["is_minor"]) for k, v in marks.items()}
    warnings = [
        f"{n['lanes']:,} lane centrelines, {n['kerbs']:,} kerb lines and {n['stoplines']:,} stop lines "
        "on main roads (service lanes and tracks are in the data but not drawn here).",
        "Opens on satellite: kerbs should sit on the road edges and lanes inside them.",
        "Lane counts and widths are mostly defaults (step 2), so misfits here usually mean a wrong default.",
    ]
    layers = [
        PreviewLayer("kerb lines", "line", feats(marks["kerbs"]), legend=False),
        PreviewLayer("lane centrelines", "line", feats(marks["lanes"]), color_by="lane_index", arrows=True),
        PreviewLayer("stop lines", "line", feats(marks["stoplines"]), legend=False),
        PreviewLayer("junction shapes", "fill", jf, visible=False, group="previous step"),
    ]
    return write_preview(page, title, layers, bbox, warnings, base="sat")


def write_report(out: Path, cells: list[dict], epsg: int) -> None:
    keys = [k for k in cells[0] if k != "geom"] if cells else []
    geoparquet.write(out / "coverage.parquet", {k: [c[k] for c in cells] for k in keys},
                     [c["geom"].wkb for c in cells], epsg, ["Polygon"])
    with open(out / "coverage.csv", "w", encoding="utf-8", newline="") as f:
        f.write(",".join(keys) + "\n")
        for c in cells:
            f.write(",".join(f"{c[k]:.3f}" if isinstance(c[k], float) else str(c[k]) for k in keys) + "\n")


def preview_report(page: Path, cells: list[dict], bbox: BBox, title: str) -> Path:
    def bucket(v: float) -> str:
        return "under 50 %" if v < 0.5 else "50 to 80 %" if v < 0.8 else "80 to 95 %" if v < 0.95 else "95 % or more"
    feats = [{"geometry": c["geom"].wkb, "links": c["links"],
              "lanes guessed": f"{c['default_lanes']:.0%}", "speed guessed": f"{c['default_speed']:.0%}",
              "width guessed": f"{c['default_width']:.0%}", "share": bucket(c["default_lanes"])}
             for c in cells]
    n = sum(c["links"] for c in cells)
    dl = sum(c["default_lanes"] * c["links"] for c in cells) / max(n, 1)
    warnings = [f"{len(cells):,} cells of 2 km with {n:,} main-road links; {dl:.0%} of their lane counts are guessed.",
                "Each cell is coloured by the share of links whose lane count came from a default. "
                "Click a cell for speed and width too.",
                "Ward boundaries are not staged yet, so the report uses a 2 km grid."]
    return write_preview(page, title, [PreviewLayer("share of guessed lane counts", "fill", to_features(feats),
                                                    color_by="share")], bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--step", type=int, choices=sorted(STEPS), default=max(STEPS))
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--report", action="store_true",
                    help="write coverage.csv/.parquet; with --preview the page shows the report")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    stage, out = base / "stage", base / "roads"
    if not (stage / "roads.parquet").exists():
        sys.exit(f"{stage / 'roads.parquet'} not found. Run: python -m scripts.s01_stage --area {args.area}")

    t0 = time.time()
    ways = read_roads(stage)
    links, nodes = build_links(ways, area_polygon(bbox))
    link_by_id = {l.link_id: l for l in links}
    print(f"Step 1: {len(ways):,} ways -> {len(links):,} links, {len(nodes):,} nodes "
          f"({sum(n.is_junction for n in nodes.values()):,} junctions, "
          f"{sum(n.is_boundary for n in nodes.values()):,} edge cuts)")

    link_attrs = None
    if args.step >= 2:
        defaults = attrs.load_defaults()
        by_id = {w.way_id: w for w in ways}
        link_attrs = [attrs.assign(l, by_id[l.way_id], defaults) for l in links]
        print(f"Step 2: attributes on {len(link_attrs):,} links, "
              f"{sum(a['width_warning'] for a in link_attrs):,} width warnings")

    bans, ban_warnings = [], []
    if args.step >= 3:
        restrictions = pq.read_table(stage / "restrictions.parquet").to_pylist()
        bans, ban_warnings = build_bans(restrictions, links)
        print(f"Step 3: {len(restrictions):,} restrictions -> {len(bans):,} banned movements, "
              f"{len(ban_warnings):,} skipped")

    clusters, polys, link_extra = None, {}, None
    if args.step >= 4:
        clusters = junctions.cluster(nodes, links, cfg.junction_merge_m)
        widths = {l.link_id: a["width_m"] for l, a in zip(links, link_attrs)}
        polys, trimmed = junctions.shapes(clusters, nodes, links, widths)
        link_extra = junctions.annotate(links, clusters, trimmed)
        size = Counter(clusters.values())
        merged = sum(1 for j in polys if size[j] > 1)
        print(f"Step 4: {len(polys):,} junction shapes, {merged:,} of them merged from several nodes, "
              f"{sum(link_extra['internal']):,} internal links")

    marks = None
    if args.step >= 5:
        marks = build_markings(links, link_attrs, link_extra, polys)
        print(f"Step 5: {len(marks['lanes']):,} lanes, {len(marks['kerbs']):,} kerbs, "
              f"{len(marks['stoplines']):,} stop lines")

    # outputs of later steps from an earlier, deeper run no longer match these links
    for step, names in LATER_OUTPUTS.items():
        if args.step < step or (step == 2 and not args.report):   # coverage only with --report
            for name in names:
                (out / name).unlink(missing_ok=True)
    write_network(out, links, nodes, cfg.epsg, link_attrs, clusters, link_extra)
    if marks:
        write_markings(out, marks, cfg.epsg)
    if args.step >= 3:
        write_bans(out, bans, link_by_id, cfg.epsg, clusters)
    if args.step >= 4:
        write_junctions(out, polys, clusters, cfg.epsg)
    cells = None
    if args.report and link_attrs:
        cells = coverage(links, link_attrs)
        write_report(out, cells, cfg.epsg)
        print(f"Report: {len(cells):,} cells -> {out / 'coverage.csv'}")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")

    if args.preview:
        page = base / "preview" / f"{STEPS[args.step]}.html"
        if cells is not None:
            page = preview_report(base / "preview" / "06_coverage.html", cells, bbox,
                                  f"Guessed road data ({args.area})")
        elif args.step == 1:
            preview_step1(page, links, nodes, stage, bbox, f"Step 1: directed links ({args.area})")
        elif args.step == 2:
            preview_step2(page, links, link_attrs, bbox, f"Step 2: lanes, speed and width ({args.area})")
        elif args.step == 3:
            preview_step3(page, bans, ban_warnings, link_by_id, bbox, f"Step 3: turn restrictions ({args.area})")
        elif args.step == 4:
            preview_step4(page, links, link_extra, polys, clusters, bbox, f"Step 4: junctions ({args.area})")
        else:
            preview_step5(page, marks, polys, bbox, f"Step 5: lanes, kerbs and stop lines ({args.area})")
        print(f"Preview written: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
