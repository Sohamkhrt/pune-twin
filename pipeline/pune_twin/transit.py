"""s08 transit: read and check a GTFS zip, snap stops to links, map-match shapes to link sequences."""
from __future__ import annotations

import csv
import heapq
import io
import math
import re
import tomllib
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "transit.toml"
REQUIRED = {"agency.txt", "stops.txt", "routes.txt", "trips.txt", "stop_times.txt"}
OPTIONAL = {"calendar.txt", "calendar_dates.txt", "shapes.txt", "feed_info.txt"}


def load_defaults(path: Path = DEFAULTS_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def read_gtfs(path: Path, max_bytes: int) -> dict[str, list[dict]]:
    """Read the known GTFS tables from a zip without extracting it; raises ValueError on a bad feed."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise ValueError(f"not a zip file: {e}") from e
    with z:
        infos = {i.filename: i for i in z.infolist() if i.filename in REQUIRED | OPTIONAL}
        missing = REQUIRED - set(infos)
        if missing:
            raise ValueError(f"feed lacks {', '.join(sorted(missing))}")
        if sum(i.file_size for i in infos.values()) > max_bytes:
            raise ValueError("feed unpacks larger than the allowed size")
        out = {}
        budget = max_bytes
        for name, info in infos.items():
            with z.open(info) as f:
                data = f.read(budget + 1)                    # the header sizes can lie; bound the real read
            budget -= len(data)
            if budget < 0:
                raise ValueError("feed unpacks larger than the allowed size")
            out[name] = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace"), newline="")))
    return out


def parse_time(s: str) -> int | None:
    """Seconds since midnight of 'H:MM:SS' (hours may exceed 23); None if blank or malformed."""
    try:
        h, m, sec = (int(x) for x in s.strip().split(":"))
    except (ValueError, AttributeError):
        return None
    return h * 3600 + m * 60 + sec if 0 <= m < 60 and 0 <= sec < 60 and h >= 0 else None


def _seq(r: dict) -> int:
    try:
        return int(r.get("stop_sequence", ""))
    except ValueError:
        return 0


def coord(r: dict) -> tuple[float, float] | None:
    """(lat, lon) of a stop row, or None when blank or malformed (GTFS allows stops without coordinates)."""
    try:
        return float(r["stop_lat"]), float(r["stop_lon"])
    except (KeyError, ValueError, TypeError):
        return None


_coord = coord


def check_feed(t: dict[str, list[dict]], d: dict) -> list[dict]:
    """Basic GTFS checks (the MobilityData validator is a Java tool and is not installed)."""
    out = []

    def add(name, bad, detail_ok, detail_bad):
        out.append({"name": name, "status": "fail" if bad else "pass", "detail": detail_bad if bad else detail_ok})
    stops = {r["stop_id"] for r in t["stops.txt"]}
    routes = {r["route_id"] for r in t["routes.txt"]}
    trips = {r["trip_id"]: r for r in t["trips.txt"]}
    add("unique ids", len(stops) != len(t["stops.txt"]) or len(trips) != len(t["trips.txt"]),
        f"{len(stops):,} stops, {len(trips):,} trips", "duplicate stop_id or trip_id")
    bad = [r for r in trips.values() if r["route_id"] not in routes]
    add("trips reference routes", bool(bad), "all trips have a route", f"{len(bad)} trips with an unknown route")
    shapes = {r["shape_id"] for r in t.get("shapes.txt", [])}
    bad = [r for r in trips.values() if r.get("shape_id") and r["shape_id"] not in shapes]
    add("trips reference shapes", bool(bad), f"{len(shapes):,} shapes", f"{len(bad)} trips with an unknown shape")
    st = t["stop_times.txt"]
    bad = [r for r in st if r["trip_id"] not in trips or r["stop_id"] not in stops]
    add("stop_times reference trips and stops", bool(bad), f"{len(st):,} stop times", f"{len(bad)} dangling rows")
    last: dict[str, int] = {}
    back = bad_fmt = 0
    for r in sorted(st, key=lambda r: (r["trip_id"], _seq(r))):
        raw = r.get("arrival_time") or r.get("departure_time") or ""
        if not raw.strip():
            continue                                         # blank times are allowed at non-timepoint stops
        a = parse_time(raw)
        if a is None:
            bad_fmt += 1
            continue
        if a < last.get(r["trip_id"], 0):
            back += 1
        last[r["trip_id"]] = a
    add("times run forward", back + bad_fmt > 0, "stop times never go back within a trip",
        f"{back} stop times earlier than the previous stop, {bad_fmt} malformed")
    lat0, lat1 = d["bbox_lat"]
    lon0, lon1 = d["bbox_lon"]
    located = [r for r in t["stops.txt"] if _coord(r) is not None]
    away = [r for r in located if not (lat0 <= _coord(r)[0] <= lat1 and lon0 <= _coord(r)[1] <= lon1)]
    add("stops near Pune", bool(away), f"every located stop inside the sanity box ({len(t['stops.txt']) - len(located)} without coordinates)",
        f"{len(away)} stops outside it")
    return out


BACK_TOL_M = 5.0     # a point may sit this far behind the previous one on the same link (noise)


def stop_snap(stop_pts: np.ndarray, link_geoms: list, max_m: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(link index, distance m, offset along link in grid m) of the nearest link per stop; index -1 beyond max_m."""
    n = len(stop_pts)
    idx, dist, off = np.full(n, -1), np.full(n, np.inf), np.full(n, np.nan)
    if not n or not link_geoms:
        return idx, dist, off
    geoms = np.asarray(link_geoms, dtype=object)
    pi, li = shapely.STRtree(geoms).query_nearest(stop_pts, max_distance=max_m, all_matches=False)
    idx[pi] = li
    dist[pi] = shapely.distance(stop_pts[pi], geoms[li])
    off[pi] = shapely.line_locate_point(geoms[li], stop_pts[pi])
    return idx, dist, off


class Network:
    """Directed link graph for the matcher: out-links per node and lengths."""

    def __init__(self, from_node: np.ndarray, to_node: np.ndarray, length_m: np.ndarray):
        self.frm, self.to, self.len = from_node, to_node, length_m
        self.out: dict[int, list[int]] = defaultdict(list)
        for i, n in enumerate(from_node.tolist()):
            self.out[n].append(i)
        self._reach: dict[int, dict] = {}

    def reach(self, link: int, max_m: float) -> dict[int, tuple[float, int]]:
        """node -> (distance from the end of `link`, link used to arrive), within max_m. Cached per link."""
        if (link, max_m) in self._reach:
            return self._reach[(link, max_m)]
        start = int(self.to[link])
        best = {start: (0.0, -1)}
        heap = [(0.0, start)]
        while heap:
            d, n = heapq.heappop(heap)
            if d > best[n][0]:
                continue
            for e in self.out.get(n, ()):
                nd = d + float(self.len[e])
                m = int(self.to[e])
                if nd <= max_m and (m not in best or nd < best[m][0]):
                    best[m] = (nd, e)
                    heapq.heappush(heap, (nd, m))
        self._reach[(link, max_m)] = best
        return best

    def path(self, a: int, b: int, max_m: float) -> list[int] | None:
        """Links to drive from the end of a to the start of b (excluding a and b), or None if too far."""
        if a == b:
            return []
        r = self.reach(a, max_m)
        node = int(self.frm[b])
        if node not in r:
            return None
        out = []
        while r[node][1] != -1:
            e = r[node][1]
            out.append(e)
            node = int(self.frm[e])
        return out[::-1]


def thin(xy: np.ndarray, spacing: float) -> np.ndarray:
    """Keep the first point, then each point at least `spacing` from the last kept one, and the last point."""
    if len(xy) <= 2:
        return xy
    keep = [0]
    for i in range(1, len(xy) - 1):
        if math.dist(xy[i], xy[keep[-1]]) >= spacing:
            keep.append(i)
    keep.append(len(xy) - 1)
    return xy[keep]


def map_match(xy: np.ndarray, link_geoms: np.ndarray, tree: shapely.STRtree, net: Network, d: dict) -> tuple[list[int], float]:
    """Viterbi match of a polyline to a link sequence. Returns (link indices, share of points matched).

    Points with no link within candidate_radius_m break the sequence; the matcher restarts after them.
    """
    pts = shapely.points(xy)
    pi, li = tree.query(pts, predicate="dwithin", distance=d["candidate_radius_m"])
    dist = shapely.distance(pts[pi], link_geoms[li])
    along = shapely.line_locate_point(link_geoms[li], pts[pi])
    cands: list[list[tuple[int, float, float]]] = [[] for _ in range(len(xy))]
    for p, l, dd, o in sorted(zip(pi.tolist(), li.tolist(), dist.tolist(), along.tolist()), key=lambda r: (r[0], r[2])):
        if len(cands[p]) < d["candidates_per_point"]:
            cands[p].append((l, dd, o))
    sigma, beta, gap = d["sigma_m"], d["beta_m"], d["max_route_gap_m"]
    links: list[int] = []
    matched = 0
    gaps = 0
    last = None                      # last link of the previous run, to count jumps between runs

    def flush(layers, back):
        nonlocal matched, gaps, last
        if not layers:
            return
        k = min(range(len(layers[-1])), key=lambda j: layers[-1][j][1])
        seq = []
        for t in range(len(layers) - 1, -1, -1):
            seq.append(layers[t][k][0])
            k = back[t][k] if t else 0
        seq.reverse()
        matched += len(seq)
        prev = last
        for l in seq:
            if prev is not None and l != prev:
                via = net.path(prev, l, gap)
                gaps += via is None
                links.extend(via or [])
            if not links or links[-1] != l:
                links.append(l)
            prev = l
        last = prev

    layers: list[list[tuple[int, float, float]]] = []      # per point: (link, best cost so far, offset along link)
    back: list[list[int]] = []
    for p in range(len(xy)):
        if not cands[p]:
            flush(layers, back)
            layers, back = [], []
            continue
        emit = [(l, 0.5 * (dd / sigma) ** 2, o) for l, dd, o in cands[p]]
        if not layers:
            layers.append(emit)
            back.append([0] * len(emit))
            continue
        step = math.dist(xy[p], xy[p - 1])
        new, bk = [], []
        for l, e, o in emit:
            best, arg = math.inf, 0
            for j, (pl, pc, po) in enumerate(layers[-1]):
                if pl == l:
                    if o < po - BACK_TOL_M:                   # links are directed: no driving backwards
                        continue
                    route = abs(o - po)
                else:
                    path = net.path(pl, l, gap)
                    if path is None:
                        continue
                    route = float(net.len[pl]) - po + sum(float(net.len[x]) for x in path) + o
                c = pc + abs(route - step) / beta
                if c < best:
                    best, arg = c, j
            if best == math.inf:
                continue
            new.append((l, best + e, o))
            bk.append(arg)
        if not new:                                   # nothing reachable: close the run and restart here
            flush(layers, back)
            layers, back = [emit], [[0] * len(emit)]
            continue
        layers.append(new)
        back.append(bk)
    flush(layers, back)
    inside = sum(1 for c in cands if c)
    share = (matched / len(xy) if len(xy) else 0.0) if inside else 0.0
    return links, share * (1 - gaps / max(len(links), 1))         # a jump in the chain counts against the match


# --- metro ---------------------------------------------------------------------------------------

LINE_NAMES = [("purple", "Purple"), ("line 1", "Purple"), ("aqua", "Aqua"), ("line 2", "Aqua"),
              ("pink", "Line 3"), ("line 3", "Line 3")]


def metro_line(tags: dict) -> str | None:
    """Which Pune Metro line a staged railway=subway way belongs to (None if it is not the metro)."""
    if tags.get("railway") not in ("subway", "light_rail", "construction", "proposed"):
        return None
    text = " ".join(str(tags.get(k, "")) for k in ("name", "line", "ref", "construction", "proposed")).lower()
    for key, name in LINE_NAMES:
        if re.search(rf"\b{key}\b", text):
            return name
    return "unknown" if re.search(r"\bmetro\b", text) else None


def metro_status(tags: dict) -> str:
    r = tags.get("railway")
    return "construction" if r == "construction" or "construction" in tags else "proposed" if r == "proposed" or "proposed" in tags else "operational"
