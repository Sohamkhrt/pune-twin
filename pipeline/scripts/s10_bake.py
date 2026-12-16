"""Stage 10: cut everything into chunk files per level of detail, and write the binary graphs.

    python -m scripts.s10_bake --area pilot

Chunk files (format in pune_twin/bake.py), one per chunk group at each render tier:
    R0 500 m   all roads, building outlines, walkways, controls, ground at 10 m
    R1 1 km    roads above service level, large buildings as boxes, ground at 20 m
    R2 2 km    primary to tertiary roads, ground at 40 m
    R3 4 km    trunk and primary roads, ground at 80 m, building height field
Graphs for the engine: road_graph.bin (directed CSR, turn bans) and ped_graph.bin (undirected CSR).
Signal plans: signals.bin (controllers, phases, approach links).
Timetables: transit.bin (stops, route patterns as link chains, trips and stop times) when s08_transit has run.
A failed s11_validate report stops the bake unless --force. PMTiles for 2D overviews are not written yet: they need an MVT encoder (tippecanoe or a Python one).

Needs data/<area> from s03 (step 5), s04, s05, s06, s07.

Output (data/<area>/bake/):  r0/ r1/ r2/ r3/ <cx>_<cy>.chk,  road_graph.bin,  ped_graph.bin,  manifest.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import shapely
from shapely import wkb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import bake, config  # noqa: E402
from pune_twin import tiles  # noqa: E402
from pune_twin import validate as v  # noqa: E402
from pune_twin import terrain as tr  # noqa: E402
from pune_twin.buildings import USE_CLASSES  # noqa: E402
from pune_twin.config import AREAS, load  # noqa: E402

MINOR = {"service", "track", "busway"}
CLASS_RANK = {"motorway": 0, "trunk": 0, "primary": 1, "secondary": 2, "tertiary": 3}   # others rank 4 and up
GROUND_RES = [10.0, 20.0, 40.0, 80.0]
# Where a value came from, best first: the viewer colours by it (green measured, amber derived, red guessed).
LANE_SRC = ["osm", "derived", "default"]
HEIGHT_SRC = ["tag", "levels", "default"]
PED_SRC = ["mapped", "connector", "generated"]
CONTROL_KINDS = ["signal", "crossing", "calming", "stop", "give_way", "level_crossing", "toll"]
# max road rank drawn per tier: 9 = every road, 4 = down to residential, 3 = tertiary, 1 = primary and trunk
TIER_ROAD_RANK = [9, 4, 3, 1]
BUILDING_MIN_AREA = [0.0, 150.0, None, None]    # None: no buildings; R3 gets a height field instead


def rank(highway: str) -> int:
    base = highway.removesuffix("_link")
    return 9 if base in MINOR else CLASS_RANK.get(base, 4)


def rings(geoms: list, simple: bool) -> list[np.ndarray]:
    out = []
    for g in geoms:
        if g.geom_type == "MultiPolygon":
            g = max(g.geoms, key=lambda p: p.area)
        if simple:
            x0, y0, x1, y1 = g.bounds
            out.append(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]))
        else:
            out.append(np.asarray(g.exterior.coords)[:-1])
    return out


def read_all(base: Path) -> dict:
    t = {}
    cols = ["link_id", "from_node", "to_node", "lanes", "speed_kmh", "width_m", "bridge", "tunnel", "is_minor",
            "internal", "highway", "length_ground_m", "src_lanes", "geometry"]
    all_links = pq.read_table(base / "roads" / "links.parquet", columns=cols).to_pylist()
    t["all_links"] = all_links          # internal links join the arms of a chowk: the graph needs them
    links = [r for r in all_links if not r["internal"]]
    t["links"] = links
    t["link_geoms"] = [wkb.loads(r["geometry"]) for r in links]
    stt = pq.read_table(base / "terrain" / "structures.parquet")
    st = {r["link_id"]: r for r in stt.to_pylist()} if "link_id" in stt.column_names else {}   # empty file: no columns
    t["structures"] = st
    t["buildings"] = pq.read_table(base / "buildings" / "buildings.parquet",
                                   columns=["osm_id", "height_m", "height_src", "use_class", "area_m2", "geometry"]).to_pylist()
    t["bld_geoms"] = [wkb.loads(r["geometry"]) for r in t["buildings"]]
    t["ped_edges"] = pq.read_table(base / "peds" / "ped_edges.parquet",
                                   columns=["edge_id", "from_node", "to_node", "kind", "src", "width_m",
                                            "length_ground_m", "geometry"]).to_pylist()
    t["ped_geoms"] = [wkb.loads(r["geometry"]) for r in t["ped_edges"]]
    t["controls"] = pq.read_table(base / "control" / "controls.parquet", columns=["kind", "geometry"]).to_pylist()
    t["bans"] = pq.read_table(base / "roads" / "turn_bans.parquet", columns=["from_link", "to_link", "via_links"]).to_pylist()
    t["ground"] = tr.read_tif(base / "terrain" / "ground.tif")
    lay = base / "layers" / "link_layers.parquet"          # inferred lighting per link (s09); optional
    t["lighting"] = ({r["link_id"]: r["lighting"] for r in pq.read_table(lay, columns=["link_id", "lighting"]).to_pylist()}
                     if lay.exists() else {})
    return t


def u32(a, what: str) -> np.ndarray:
    a = np.asarray(a, dtype=np.int64)
    if len(a) and (a.min() < 0 or a.max() > 2 ** 32 - 1):
        raise ValueError(f"{what} does not fit in u32")
    return a.astype(np.uint32)


def feature_arrays(t: dict) -> dict:
    """Everything numeric about every feature, computed once and sliced per chunk."""
    links = t["links"]
    mid = shapely.line_interpolate_point(np.array(t["link_geoms"], dtype=object), 0.5, normalized=True)
    rd = {"id": np.array([l["link_id"] for l in links], np.int64), "from": np.array([l["from_node"] for l in links], np.int64),
          "to": np.array([l["to_node"] for l in links], np.int64),
          "lanes": np.array([min(l["lanes"] or 0, 255) for l in links], np.uint8),
          "speed": np.array([l["speed_kmh"] or 0 for l in links], np.float32),
          "width": np.array([l["width_m"] or 0 for l in links], np.float32),
          "lit": np.array([round(100 * (t["lighting"].get(l["link_id"]) or 0)) for l in links], np.uint8),   # inferred, percent
          "src": np.array([LANE_SRC.index(l["src_lanes"]) if l["src_lanes"] in LANE_SRC else 2 for l in links], np.uint8),
          "flags": np.array([l["bridge"] * 1 + l["tunnel"] * 2 + l["is_minor"] * 4 for l in links], np.uint8),
          "zs": np.array([t["structures"].get(l["link_id"], {}).get("z_start", np.nan) for l in links], np.float32),
          "ze": np.array([t["structures"].get(l["link_id"], {}).get("z_end", np.nan) for l in links], np.float32),
          "rank": np.array([rank(l["highway"]) for l in links]),
          "x": shapely.get_x(mid), "y": shapely.get_y(mid),
          "parts": [np.asarray(g.coords) for g in t["link_geoms"]]}
    bg = np.array(t["bld_geoms"], dtype=object)
    c = shapely.centroid(bg)
    bd = {"id": np.array([b["osm_id"] for b in t["buildings"]], np.int64),
          "h": np.array([b["height_m"] for b in t["buildings"]], np.float32),
          "use": np.array([USE_CLASSES.index(b["use_class"]) if b["use_class"] in USE_CLASSES else len(USE_CLASSES) - 1
                           for b in t["buildings"]], np.uint8),
          "src": np.array([HEIGHT_SRC.index(b["height_src"]) if b["height_src"] in HEIGHT_SRC else 2 for b in t["buildings"]], np.uint8),
          "area": np.array([b["area_m2"] for b in t["buildings"]]), "x": shapely.get_x(c), "y": shapely.get_y(c),
          "geoms": t["bld_geoms"]}
    pg = np.array(t["ped_geoms"], dtype=object)
    pm = shapely.line_interpolate_point(pg, 0.5, normalized=True)
    kinds = sorted({e["kind"] for e in t["ped_edges"]})
    pd = {"kind": np.array([kinds.index(e["kind"]) for e in t["ped_edges"]], np.uint8),
          "src": np.array([PED_SRC.index(e["src"]) if e["src"] in PED_SRC else 2 for e in t["ped_edges"]], np.uint8),
          "width": np.array([e["width_m"] for e in t["ped_edges"]], np.float32),
          "x": shapely.get_x(pm), "y": shapely.get_y(pm), "parts": [np.asarray(g.coords) for g in t["ped_geoms"]]}
    cp = [wkb.loads(r["geometry"]) for r in t["controls"]]
    ct = {"kind": np.array([CONTROL_KINDS.index(r["kind"]) if r["kind"] in CONTROL_KINDS else 255
                            for r in t["controls"]], np.uint8),
          "x": np.array([p.x for p in cp]), "y": np.array([p.y for p in cp])}
    return {"rd": rd, "bd": bd, "pd": pd, "ct": ct, "ped_kinds": kinds}


def chunk_sections(tier: int, cx: int, cy: int, size: float, f: dict, sel: dict, ground: tr.Grid) -> dict:
    o = (cx * size, cy * size)
    s: dict[str, np.ndarray] = {"origin": np.array(o, np.float32), "size": np.array([size], np.float32)}
    i = sel["rd"]
    if len(i):
        rd = f["rd"]
        p = bake.polylines([rd["parts"][k] for k in i], o)
        s.update({"rd_id": rd["id"][i], "rd_from": rd["from"][i], "rd_to": rd["to"][i], "rd_lanes": rd["lanes"][i],
                  "rd_speed": rd["speed"][i], "rd_src": rd["src"][i], "rd_lit": rd["lit"][i], "rd_width": rd["width"][i], "rd_flags": rd["flags"][i],
                  "rd_zs": rd["zs"][i], "rd_ze": rd["ze"][i], "rd_start": p["start"], "rd_count": p["count"],
                  "rd_xy": p["xy"]})
    i = sel["bd"]
    if len(i):
        bd = f["bd"]
        p = bake.polylines(rings([bd["geoms"][k] for k in i], tier > 0), o)
        s.update({"bd_id": bd["id"][i], "bd_h": bd["h"][i], "bd_use": bd["use"][i], "bd_src": bd["src"][i], "bd_start": p["start"],
                  "bd_count": p["count"], "bd_xy": p["xy"]})
    i = sel["pd"]
    if len(i):
        pd = f["pd"]
        p = bake.polylines([pd["parts"][k] for k in i], o)
        s.update({"pd_kind": pd["kind"][i], "pd_src": pd["src"][i], "pd_width": pd["width"][i], "pd_start": p["start"],
                  "pd_count": p["count"], "pd_xy": p["xy"]})
    i = sel["ct"]
    if len(i):
        ct = f["ct"]
        s.update({"ct_kind": ct["kind"][i],
                  "ct_xy": np.stack([ct["x"][i] - o[0], ct["y"][i] - o[1]], axis=1).astype(np.float32).ravel()})
    step = size / (bake.GRID_N - 1)
    gx, gy = np.meshgrid(o[0] + step * np.arange(bake.GRID_N), o[1] + step * np.arange(bake.GRID_N))
    s["ground"] = ground.sample(gx.ravel(), gy.ravel()).astype(np.float32)
    if tier == 3:
        bd = f["bd"]
        s["bld_hf"] = bake.height_field(bd["x"][sel["bd_all"]], bd["y"][sel["bd_all"]], bd["h"][sel["bd_all"]], o, size).ravel()
    return s


def select(tier: int, size: float, f: dict, bounds: tuple[float, float, float, float]) -> dict[tuple[int, int], dict]:
    """Per chunk: indices of the features this tier draws there. Every chunk over the ground grid gets an entry."""
    rd, bd, pd, ct = f["rd"], f["bd"], f["pd"], f["ct"]
    pick = {"rd": np.nonzero(rd["rank"] <= TIER_ROAD_RANK[tier])[0]}
    min_area = BUILDING_MIN_AREA[tier]
    pick["bd"] = np.nonzero(bd["area"] >= min_area)[0] if min_area is not None else np.zeros(0, int)
    pick["pd"] = np.arange(len(pd["x"])) if tier == 0 else np.zeros(0, int)
    pick["ct"] = np.arange(len(ct["x"])) if tier == 0 else np.zeros(0, int)
    groups = {}
    for k, src in (("rd", rd), ("bd", bd), ("pd", pd), ("ct", ct)):
        ix = pick[k]
        for key, idx in bake.group_by_chunk(*bake.chunk_ids(src["x"][ix], src["y"][ix], size)).items():
            groups.setdefault(key, {n: np.zeros(0, int) for n in ("rd", "bd", "pd", "ct")})[k] = ix[idx]
    x0, y0, x1, y1 = bounds
    for cx in range(int(np.floor(x0 / size)), int(np.ceil(x1 / size))):
        for cy in range(int(np.floor(y0 / size)), int(np.ceil(y1 / size))):
            groups.setdefault((cx, cy), {n: np.zeros(0, int) for n in ("rd", "bd", "pd", "ct")})
    if tier == 3:
        allb = bake.group_by_chunk(*bake.chunk_ids(bd["x"], bd["y"], size))
        for key in allb:
            groups.setdefault(key, {n: np.zeros(0, int) for n in ("rd", "bd", "pd", "ct")})
        for key in groups:
            groups[key]["bd_all"] = allb.get(key, np.zeros(0, int))
    return groups


def ground_bounds(g: tr.Grid) -> tuple[float, float, float, float]:
    h, w = g.z.shape
    return g.transform.c, g.transform.f - h * g.transform.a, g.transform.c + w * g.transform.a, g.transform.f


def road_graph(t: dict) -> bytes:
    links = t["all_links"]
    fr = np.array([l["from_node"] for l in links], np.int64)
    to = np.array([l["to_node"] for l in links], np.int64)
    nodes, inv = np.unique(np.concatenate([fr, to]), return_inverse=True)
    f, g = inv[:len(fr)], inv[len(fr):]
    order = np.argsort(f, kind="stable")
    off = np.concatenate([[0], np.cumsum(np.bincount(f, minlength=len(nodes)))]).astype(np.uint32)
    ids = np.array([l["link_id"] for l in links], np.int64)
    pos = {int(i): k for k, i in enumerate(ids)}
    csr = np.empty(len(order), np.int64)
    csr[order] = np.arange(len(order))                       # position of each link in the CSR edge arrays
    bans = [(csr[pos[b["from_link"]]], csr[pos[b["to_link"]]]) for b in t["bans"]
            if b["from_link"] in pos and b["to_link"] in pos and not b["via_links"]]
    return bake.pack({"g_node_id": nodes.astype(np.int64), "g_off": off, "g_to": g[order].astype(np.uint32),
                      "g_link": ids[order],
                      "g_len": np.array([l["length_ground_m"] for l in links], np.float32)[order],
                      "g_speed": np.array([l["speed_kmh"] or 0 for l in links], np.float32)[order],
                      "g_lanes": np.array([min(l["lanes"] or 0, 255) for l in links], np.uint8)[order],
                      "tb_from": u32([b[0] for b in bans], "ban"), "tb_to": u32([b[1] for b in bans], "ban")})


def ped_graph(t: dict, kinds: list[str]) -> bytes:
    e = t["ped_edges"]
    a = np.array([x["from_node"] for x in e], np.int64)
    b = np.array([x["to_node"] for x in e], np.int64)
    nodes, inv = np.unique(np.concatenate([a, b]), return_inverse=True)
    src = np.concatenate([inv[:len(a)], inv[len(a):]])
    dst = np.concatenate([inv[len(a):], inv[:len(a)]])
    order = np.argsort(src, kind="stable")
    off = np.concatenate([[0], np.cumsum(np.bincount(src, minlength=len(nodes)))]).astype(np.uint32)
    eid = np.concatenate([[x["edge_id"] for x in e]] * 2)
    ln = np.concatenate([[x["length_ground_m"] for x in e]] * 2).astype(np.float32)
    kd = np.concatenate([[kinds.index(x["kind"]) for x in e]] * 2).astype(np.uint8)
    wd = np.concatenate([[x["width_m"] for x in e]] * 2).astype(np.float32)
    return bake.pack({"pg_node_id": nodes.astype(np.int64), "pg_off": off, "pg_to": dst[order].astype(np.uint32),
                      "pg_edge": eid[order].astype(np.int64), "pg_len": ln[order], "pg_kind": kd[order],
                      "pg_width": wd[order]})


def signals_bin(base: Path) -> bytes | None:
    """Fixed-time signal plans for the engine: per controller its phases, per phase the incoming links that get green."""
    d = base / "control"
    if not (d / "signals.parquet").exists() or not (d / "signal_phases.parquet").exists():
        return None
    ctl = sorted(pq.read_table(d / "signals.parquet", columns=["controller_id", "src", "cycle_s"]).to_pylist(),
                 key=lambda r: r["controller_id"])
    ph = pq.read_table(d / "signal_phases.parquet").to_pylist()
    by: dict[int, list[dict]] = {}
    for p in ph:
        by.setdefault(p["controller_id"], []).append(p)
    rows = [(i, p) for i, c in enumerate(ctl) for p in sorted(by.get(c["controller_id"], []), key=lambda p: p["phase"])]
    n_ph = np.bincount([i for i, _ in rows], minlength=len(ctl))
    ap = [list(p["approach_links"] or []) for _, p in rows]
    off = lambda c: np.concatenate([[0], np.cumsum(c)]).astype(np.uint32)       # noqa: E731
    return bake.pack({
        "sg_id": np.array([c["controller_id"] for c in ctl], np.int64),
        "sg_cycle": np.array([c["cycle_s"] for c in ctl], np.float32),
        "sg_inferred": np.array([c["src"] != "osm" for c in ctl], np.uint8),
        "sg_ph_off": off(n_ph),
        "sg_ph_start": np.array([p["start_s"] for _, p in rows], np.float32),
        "sg_ph_green": np.array([p["green_s"] for _, p in rows], np.float32),
        "sg_ph_amber": np.array([p["amber_s"] for _, p in rows], np.float32),
        "sg_ph_allred": np.array([p["all_red_s"] for _, p in rows], np.float32),
        "sg_ap_off": off([len(a) for a in ap]),
        "sg_ap_link": np.array([l for a in ap for l in a], np.int64)})


def transit_bin(base: Path, origin: tuple[float, float]) -> tuple[bytes, dict] | None:
    """Stops, route patterns (link chains) and timetabled trips in CSR form; None when s08 has not run."""
    d = base / "transit"
    if not (d / "trips.parquet").exists():
        return None
    stops = pq.read_table(d / "stops.parquet", columns=["stop_id", "link_id", "offset_m", "geometry"]).to_pylist()
    sidx = {s["stop_id"]: i for i, s in enumerate(stops)}
    pts = [wkb.loads(s["geometry"]) for s in stops]
    sl = pq.read_table(d / "shape_links.parquet").to_pylist()
    chains: dict[str, list[int]] = {}
    for r in sorted(sl, key=lambda r: (r["shape_id"], r["seq"])):
        chains.setdefault(r["shape_id"], []).append(r["link_id"])
    shapes = sorted(chains)
    sh_i = {s: i for i, s in enumerate(shapes)}
    trips = [t for t in pq.read_table(d / "trips.parquet").to_pylist() if t["shape_id"] in sh_i]
    routes = sorted({t["route_id"] for t in trips})
    services = sorted({t["service_id"] for t in trips})
    t_i = {t["trip_id"]: i for i, t in enumerate(trips)}
    st = [r for r in pq.read_table(d / "stop_times.parquet").to_pylist() if r["trip_id"] in t_i and r["stop_id"] in sidx]
    st.sort(key=lambda r: (t_i[r["trip_id"]], r["stop_seq"]))
    cnt = np.bincount([t_i[r["trip_id"]] for r in st], minlength=len(trips))
    off = lambda c: np.concatenate([[0], np.cumsum(c)]).astype(np.uint32)       # noqa: E731
    sec = {
        "tr_stop_link": np.array([s["link_id"] for s in stops], np.int64),
        "tr_stop_off": np.array([0.0 if s["offset_m"] != s["offset_m"] else s["offset_m"] for s in stops], np.float32),
        "tr_stop_xy": np.array([[p.x - origin[0], p.y - origin[1]] for p in pts], np.float32).ravel(),
        "tr_pat_off": off([len(chains[s]) for s in shapes]),
        "tr_pat_link": np.array([l for s in shapes for l in chains[s]], np.int64),
        "tr_trip_pat": np.array([sh_i[t["shape_id"]] for t in trips], np.uint32),
        "tr_trip_route": np.array([routes.index(t["route_id"]) for t in trips], np.uint32),
        "tr_trip_service": np.array([services.index(t["service_id"]) for t in trips], np.uint8),
        "tr_trip_dir": np.array([t["direction_id"] for t in trips], np.uint8),
        "tr_st_off": off(cnt),
        "tr_st_stop": np.array([sidx[r["stop_id"]] for r in st], np.uint32),
        "tr_st_arr": np.array([r["arrival_s"] for r in st], np.int32),
        "tr_st_dep": np.array([r["departure_s"] for r in st], np.int32)}
    meta = {"stops": [s["stop_id"] for s in stops], "patterns": shapes, "routes": routes, "services": services}
    return bake.pack(sec), meta


OVERVIEW_ZOOMS = (8, 14)
ROAD_ZOOM = {"motorway": 8, "trunk": 8, "primary": 9, "secondary": 11, "tertiary": 12}     # others: 13
SKIP_AT_OVERVIEW = {"footway", "path", "steps", "pedestrian", "cycleway", "track"}


def overview(base: Path, t: dict, epsg: int, path: Path) -> int:
    """overview.pmtiles for the 2D map: roads by class, metro lines and stations, bus stops. Zoom 8 to 14."""
    from pyproj import Transformer
    links = [l for l in t["all_links"] if not l["internal"] and l["highway"] not in SKIP_AT_OVERVIEW]
    layers = {"roads": {"geoms": tiles.to_mercator(np.array([wkb.loads(l["geometry"]) for l in links], dtype=object), epsg),
                        "props": [{"class": l["highway"]} for l in links],
                        "min_zoom": [ROAD_ZOOM.get(l["highway"].removesuffix("_link"), 13) for l in links]}}
    d = base / "transit"
    for name, stem, zoom, keys in (("metro_lines", "metro_lines", 8, ("line", "status")), ("metro_stations", "metro_stations", 11, ("name", "status")),
                                   ("bus_stops", "stops", 14, ("name",))):
        if (d / f"{stem}.parquet").exists():
            rows = pq.read_table(d / f"{stem}.parquet").to_pylist()
            if rows:
                layers[name] = {"geoms": tiles.to_mercator(np.array([wkb.loads(r["geometry"]) for r in rows], dtype=object), epsg),
                                "props": [{k: r[k] for k in keys} for r in rows], "min_zoom": [zoom] * len(rows)}
    g = shapely.bounds(layers["roads"]["geoms"])
    to_ll = Transformer.from_crs(3857, 4326, always_xy=True)
    w, s = to_ll.transform(g[:, 0].min(), g[:, 1].min())
    e, n = to_ll.transform(g[:, 2].max(), g[:, 3].max())
    return tiles.write_pmtiles(path, layers, (w, s, e, n), *OVERVIEW_ZOOMS)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--force", action="store_true", help="bake even if s11_validate failed")
    args = ap.parse_args(argv)
    cfg = load()
    base = config.area_dir(args.area)
    need = ["roads/links.parquet", "roads/turn_bans.parquet", "control/controls.parquet", "peds/ped_edges.parquet",
            "buildings/buildings.parquet", "terrain/ground.tif", "terrain/structures.parquet"]
    missing = [p for p in need if not (base / p).exists()]
    if missing:
        sys.exit(f"{base} incomplete, missing {', '.join(missing)}. Run s03_roads (step 5), s04_control, s05_peds, "
                 f"s06_buildings and s07_terrain with --area {args.area}")
    report = base / "validate" / "report.json"
    if report.exists() and not args.force:
        rep = json.loads(report.read_text(encoding="utf-8"))
        if rep["status"] == "fail":
            sys.exit(f"Validation failed, see {report.with_suffix('.md')}. Fix the data, rerun s11_validate, or use --force")
        stale = v.stale_inputs(base, rep.get("inputs", {}))
        if stale:
            sys.exit(f"Validation report is out of date ({', '.join(stale)} changed). Rerun s11_validate, or use --force")
    if not report.exists():
        print(f"Warning: not validated (no {report}); run python -m scripts.s11_validate --area {args.area}")
    t0 = time.time()
    t = read_all(base)
    f = feature_arrays(t)
    out = base / "bake"
    manifest = {"version": bake.VERSION, "epsg": cfg.epsg, "origin": [cfg.origin_easting, cfg.origin_northing],
                "grid_n": bake.GRID_N, "tiers": [], "ped_kinds": f["ped_kinds"], "use_classes": USE_CLASSES,
                "control_kinds": CONTROL_KINDS, "provenance": {"road_lanes": LANE_SRC, "building_height": HEIGHT_SRC, "walkway": PED_SRC}}
    for tier, size in enumerate(cfg.lod_group_sizes_m[:4]):
        d = out / f"r{tier}"
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.chk"):
            old.unlink()
        groups = select(tier, float(size), f, ground_bounds(t["ground"]))
        total = 0
        for (cx, cy), sel in groups.items():
            data = bake.pack(chunk_sections(tier, cx, cy, float(size), f, sel, t["ground"]))
            (d / f"{cx}_{cy}.chk").write_bytes(data)
            total += len(data)
        manifest["tiers"].append({"tier": tier, "size_m": size, "chunks": sorted(f"{k[0]}_{k[1]}" for k in groups),
                                  "bytes": total})
        print(f"R{tier}: {len(groups):,} chunks of {size} m, {total / 1e6:,.1f} MB")
    tb = transit_bin(base, (cfg.origin_easting, cfg.origin_northing))
    if tb:
        (out / "transit.bin").write_bytes(tb[0])
        manifest["transit"] = tb[1]
    else:
        print("No transit data (run s08_transit); transit.bin not written")
    n_tiles = overview(base, t, cfg.epsg, out / "overview.pmtiles")
    manifest["overview"] = {"file": "overview.pmtiles", "zooms": list(OVERVIEW_ZOOMS), "tiles": n_tiles}
    print(f"Overview: {n_tiles:,} tiles, {(out / 'overview.pmtiles').stat().st_size / 1e6:,.1f} MB")
    (out / "road_graph.bin").write_bytes(road_graph(t))
    sg = signals_bin(base)
    if sg:
        (out / "signals.bin").write_bytes(sg)
    (out / "ped_graph.bin").write_bytes(ped_graph(t, f["ped_kinds"]))
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"Graphs: road {(out / 'road_graph.bin').stat().st_size / 1e6:.1f} MB, "
          f"ped {(out / 'ped_graph.bin').stat().st_size / 1e6:.1f} MB")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")


if __name__ == "__main__":
    main()
