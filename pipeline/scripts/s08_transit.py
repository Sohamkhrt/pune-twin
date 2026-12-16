"""Stage 08: PMPML GTFS feed checked, stops snapped to links, shapes map-matched to link sequences; metro lines.

    python -m scripts.s08_transit --area pilot --preview [--force]

Feed: data/raw/gtfs/pmpml_gtfs.zip (github.com/croyla/pmpml-gtfs, MIT-0). It is read without being unpacked,
and checked here (references, forward times, coordinates); the MobilityData validator is a Java tool and is not
used. A failed check stops the stage unless --force.
Stops are snapped to the nearest road link, and again per route pattern to the links its shape follows.
Shapes are matched with a hidden Markov model over the road network (config/transit.toml).
Metro: Pune Metro railway ways staged by s01 (no route relations are staged, so gaps are not filled).

Needs data/<area>/roads (s03 step 5) and data/<area>/stage (s01).

Output (data/<area>/transit/):
    stops.parquet  patterns.parquet  shape_links.parquet  stop_links.parquet  trips.parquet
    stop_times.parquet  routes.parquet  metro_lines.parquet  metro_stations.parquet  feed_checks.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely
from shapely import wkb
from shapely.geometry import LineString

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, crs, geoparquet  # noqa: E402
from pune_twin import transit as tt  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402

FEED = "pmpml_gtfs.zip"
AREA_PAD_M = 100.0     # shape points this far outside the area still count, so edges match properly


def read_links(base: Path):
    cols = ["link_id", "from_node", "to_node", "length_grid_m", "internal", "geometry"]
    rows = pq.read_table(base / "roads" / "links.parquet", columns=cols).to_pylist()
    geoms = np.array([wkb.loads(r["geometry"]) for r in rows], dtype=object)
    net = tt.Network(np.array([r["from_node"] for r in rows], np.int64), np.array([r["to_node"] for r in rows], np.int64),
                     np.array([r["length_grid_m"] for r in rows]))
    return rows, geoms, net


def project(lon, lat, epsg):
    e, n = crs.lonlat_to_utm(np.asarray(lon, float), np.asarray(lat, float), epsg)
    return np.asarray(e), np.asarray(n)


def _runs(mask: np.ndarray) -> list[slice]:
    """Slices of the contiguous True stretches of a boolean array."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(int), [0]])))
    return [slice(a, b) for a, b in zip(edges[::2], edges[1::2])]


def build(feed: dict, rows, geoms, net, area, epsg: int, d: dict, log=print):
    stops = feed["stops.txt"]
    stops = [s for s in stops if tt.coord(s) is not None]             # GTFS allows stops without coordinates
    se, sn = project([float(s["stop_lon"]) for s in stops], [float(s["stop_lat"]) for s in stops], epsg)
    spts = shapely.points(np.column_stack([se, sn]))
    inside = shapely.contains(area, spts)
    keep = np.nonzero(inside)[0]
    usable = np.array([not r["internal"] for r in rows])
    road_ix = np.nonzero(usable)[0]
    idx, dist, off = tt.stop_snap(spts[keep], list(geoms[road_ix]), d["max_stop_snap_m"])
    stop_rows = {}
    for k, i in enumerate(keep):
        li = int(road_ix[idx[k]]) if idx[k] >= 0 else -1
        stop_rows[stops[i]["stop_id"]] = {"stop_id": stops[i]["stop_id"], "name": stops[i].get("stop_name", ""),
                                          "link_id": rows[li]["link_id"] if li >= 0 else -1,
                                          "offset_m": float(off[k]) if li >= 0 else float("nan"),
                                          "dist_m": float(dist[k]) if li >= 0 else float("nan"),
                                          "geom": spts[i], "li": li}
    log(f"{len(stop_rows):,} of {len(stops):,} stops in the area; {sum(r['li'] < 0 for r in stop_rows.values()):,} "
        f"farther than {d['max_stop_snap_m']:.0f} m from a link")
    # shapes -> points inside the padded area
    by_shape: dict[str, list] = defaultdict(list)
    for r in feed.get("shapes.txt", []):
        by_shape[r["shape_id"]].append((int(r["shape_pt_sequence"]), float(r["shape_pt_lon"]), float(r["shape_pt_lat"])))
    padded = area.buffer(AREA_PAD_M)
    tree = shapely.STRtree(geoms)
    trips_by_shape = defaultdict(list)
    for t in feed["trips.txt"]:
        trips_by_shape[t.get("shape_id", "")].append(t)
    patterns, shape_links = [], {}
    for sid, pts in by_shape.items():
        pts.sort()
        e, n = project([p[1] for p in pts], [p[2] for p in pts], epsg)
        xy = np.column_stack([e, n])
        ins = shapely.contains_xy(padded, xy[:, 0], xy[:, 1])
        links, total, good, kept = [], 0, 0.0, []
        for run in _runs(ins):                                         # each stretch inside the area on its own
            seg = tt.thin(xy[run], d["shape_spacing_m"])
            if len(seg) < 2:
                continue
            ls, sh = tt.map_match(seg, geoms, tree, net, d)
            links += [l for l in ls if not links or links[-1] != l]
            total += len(seg)
            good += sh * len(seg)
            kept.append(seg)
        if not total:
            continue
        xy = np.concatenate(kept)
        share = good / total
        shape_links[sid] = links
        trips = trips_by_shape.get(sid, [])
        patterns.append({"shape_id": sid, "route_id": trips[0]["route_id"] if trips else "", "n_trips": len(trips),
                         "n_points": len(xy), "n_links": len(links), "matched_share": round(share, 3),
                         "quality": "ok" if share >= d["min_matched_share"] else "poor", "geom": LineString(xy)})
    log(f"{len(patterns):,} route patterns matched; {sum(p['quality'] == 'poor' for p in patterns):,} poor "
        f"(under {d['min_matched_share']:.0%} of points matched)")
    # per-pattern stop snapping
    stops_on: dict[str, set[str]] = defaultdict(set)
    trip_shape = {t["trip_id"]: t.get("shape_id", "") for t in feed["trips.txt"]}
    for r in feed["stop_times.txt"]:
        if r["stop_id"] in stop_rows:
            stops_on[trip_shape.get(r["trip_id"], "")].add(r["stop_id"])
    stop_links = []
    for sid, ids in stops_on.items():
        chain = shape_links.get(sid)
        if not chain:
            continue
        cl = list(dict.fromkeys(chain))
        cg = geoms[cl]
        for stop_id in ids:
            p = stop_rows[stop_id]["geom"]
            dd = shapely.distance(p, cg)
            j = int(np.argmin(dd))
            if dd[j] <= d["max_stop_snap_m"]:
                stop_links.append({"shape_id": sid, "stop_id": stop_id, "link_id": rows[cl[j]]["link_id"],
                                   "offset_m": float(shapely.line_locate_point(cg[j], p)), "dist_m": float(dd[j])})
    return stop_rows, patterns, shape_links, stop_links


def _secs(s) -> int:
    t = tt.parse_time(s)
    return -1 if t is None else t        # 0 (midnight) is a real time; -1 means blank


def write_all(out: Path, feed, stop_rows, patterns, shape_links, stop_links, rows, epsg):
    out.mkdir(parents=True, exist_ok=True)
    srows = list(stop_rows.values())
    geoparquet.write(out / "stops.parquet", {k: [r[k] for r in srows] for k in ("stop_id", "name", "link_id", "offset_m", "dist_m")},
                     [wkb.dumps(r["geom"]) for r in srows], epsg, ["Point"])
    geoparquet.write(out / "patterns.parquet", {k: [p[k] for p in patterns] for k in
                                               ("shape_id", "route_id", "n_trips", "n_points", "n_links", "matched_share", "quality")},
                     [wkb.dumps(p["geom"]) for p in patterns], epsg, ["LineString"])
    sl = [(sid, i, rows[l]["link_id"]) for sid, ls in shape_links.items() for i, l in enumerate(ls)]
    pq.write_table(pa.table({"shape_id": [x[0] for x in sl], "seq": pa.array([x[1] for x in sl], pa.int32()),
                             "link_id": pa.array([x[2] for x in sl], pa.int64())}), out / "shape_links.parquet")
    pq.write_table(pa.Table.from_pylist(stop_links, schema=pa.schema([
        ("shape_id", pa.string()), ("stop_id", pa.string()), ("link_id", pa.int64()), ("offset_m", pa.float64()),
        ("dist_m", pa.float64())])), out / "stop_links.parquet")
    matched = {p["shape_id"] for p in patterns}
    trips = [t for t in feed["trips.txt"] if t.get("shape_id", "") in matched]
    pq.write_table(pa.Table.from_pylist([{"trip_id": t["trip_id"], "route_id": t["route_id"], "service_id": t.get("service_id", ""),
                                          "direction_id": int(t.get("direction_id") or 0), "shape_id": t.get("shape_id", ""),
                                          "headsign": t.get("trip_headsign", "")} for t in trips],
                                        schema=pa.schema([("trip_id", pa.string()), ("route_id", pa.string()), ("service_id", pa.string()),
                                                          ("direction_id", pa.int32()), ("shape_id", pa.string()), ("headsign", pa.string())])),
                   out / "trips.parquet")
    ids = {t["trip_id"] for t in trips}
    st = [r for r in feed["stop_times.txt"] if r["trip_id"] in ids and r["stop_id"] in stop_rows]
    pq.write_table(pa.Table.from_pylist([{"trip_id": r["trip_id"], "stop_seq": int(r["stop_sequence"]), "stop_id": r["stop_id"],
                                          "arrival_s": _secs(r.get("arrival_time")), "departure_s": _secs(r.get("departure_time"))} for r in st],
                                        schema=pa.schema([("trip_id", pa.string()), ("stop_seq", pa.int32()), ("stop_id", pa.string()),
                                                          ("arrival_s", pa.int32()), ("departure_s", pa.int32())])),
                   out / "stop_times.parquet")
    used = {t["route_id"] for t in trips}
    pq.write_table(pa.Table.from_pylist([{"route_id": r["route_id"], "short_name": r.get("route_short_name", ""),
                                          "long_name": r.get("route_long_name", "")} for r in feed["routes.txt"] if r["route_id"] in used],
                                        schema=pa.schema([("route_id", pa.string()), ("short_name", pa.string()), ("long_name", pa.string())])),
                   out / "routes.parquet")
    return len(trips), len(st)


def _layer(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0                         # absent, or a value like "-1;-2"


def metro(base: Path, area, out: Path, epsg: int) -> tuple[int, int]:
    lines, stations = [], []
    for r in pq.read_table(base / "stage" / "rail.parquet").to_pylist():
        tags = json.loads(r["tags"])
        line = tt.metro_line(tags)
        g = wkb.loads(r["geometry"])
        if line and area.intersects(g):
            lines.append({"osm_id": r["osm_id"], "line": line, "status": tt.metro_status(tags), "name": tags.get("name", ""),
                          "layer": _layer(tags.get("layer")), "geom": g})
    for r in pq.read_table(base / "stage" / "control.parquet").to_pylist():
        tags = json.loads(r["tags"])
        if tags.get("station") == "subway" or (tags.get("railway") == "station" and "metro" in str(tags.get("network", "")).lower()):
            g = wkb.loads(r["geometry"])
            if area.contains(g):
                stations.append({"osm_id": r["osm_id"], "name": tags.get("name", ""), "network": tags.get("network", ""),
                                 "status": "proposed" if tags.get("railway") == "proposed" else "operational", "geom": g})
    for name, rows_, gt in (("metro_lines", lines, "LineString"), ("metro_stations", stations, "Point")):
        keys = [k for k in rows_[0] if k != "geom"] if rows_ else ["osm_id", "name"]
        geoparquet.write(out / f"{name}.parquet", {k: [r[k] for r in rows_] for k in keys}, [wkb.dumps(r["geom"]) for r in rows_], epsg, [gt])
    return len(lines), len(stations)


def preview_transit(page: Path, stop_rows, patterns, base: Path, bbox: BBox, title: str, epsg: int) -> Path:
    pat = [{"geometry": wkb.dumps(p["geom"]), "route": p["route_id"], "match": p["quality"], "matched": p["matched_share"]} for p in patterns]
    stp = [{"geometry": wkb.dumps(r["geom"]), "stop": r["name"], "snap": "no link within reach" if r["li"] < 0 else "snapped"}
           for r in stop_rows.values()]
    poor = sum(p["quality"] == "poor" for p in patterns)
    warnings = [f"{len(patterns):,} route patterns, {poor:,} matched poorly (grey lines are raw shapes, not matched links).",
                f"{sum(r['li'] < 0 for r in stop_rows.values()):,} of {len(stop_rows):,} stops have no link within reach."]
    return write_preview(page, title, [PreviewLayer("route shapes", "line", to_features(pat, epsg=epsg), color_by="match"),
                                       PreviewLayer("stops", "point", to_features(stp, epsg=epsg), color_by="snap")], bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--force", action="store_true", help="continue although a feed check failed")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    zpath = config.RAW_DIR / "gtfs" / FEED
    if not zpath.exists():
        sys.exit(f"No GTFS feed at {zpath}. Download pmpml_gtfs.zip from github.com/croyla/pmpml-gtfs into data/raw/gtfs/")
    if not (base / "roads" / "links.parquet").exists() or not (base / "stage" / "rail.parquet").exists():
        sys.exit(f"{base} incomplete. Run: python -m scripts.s01_stage --area {args.area}, then "
                 f"python -m scripts.s03_roads --area {args.area} --step 5")
    from scripts.s03_roads import area_polygon
    t0 = time.time()
    d = tt.load_defaults()
    try:
        feed = tt.read_gtfs(zpath, d["max_zip_bytes"])
    except (ValueError, OSError, KeyError) as e:
        sys.exit(f"Cannot read {zpath}: {e}")
    checks = tt.check_feed(feed, d)
    out = base / "transit"
    out.mkdir(parents=True, exist_ok=True)
    (out / "feed_checks.json").write_text(json.dumps(checks, indent=1), encoding="utf-8")
    for c in checks:
        print(f"{c['status']:5s} {c['name']}: {c['detail']}")
    if any(c["status"] == "fail" for c in checks) and not args.force:
        sys.exit("Feed check failed; see above, or rerun with --force")
    area = area_polygon(bbox)
    rows, geoms, net = read_links(base)
    stop_rows, patterns, shape_links, stop_links = build(feed, rows, geoms, net, area, cfg.epsg, d)
    n_trips, n_st = write_all(out, feed, stop_rows, patterns, shape_links, stop_links, rows, cfg.epsg)
    n_lines, n_stations = metro(base, area, out, cfg.epsg)
    print(f"{n_trips:,} trips, {n_st:,} stop times, {len(stop_links):,} stop-on-pattern snaps; "
          f"metro: {n_lines} line ways, {n_stations} stations")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")
    if args.preview:
        page = preview_transit(base / "preview" / "23_transit.html", stop_rows, patterns, base, bbox,
                               f"Transit ({args.area})", cfg.epsg)
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
