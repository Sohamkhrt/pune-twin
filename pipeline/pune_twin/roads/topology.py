"""s03 step 1: split ways at junctions into directed links, cut at the area edge."""
from __future__ import annotations

from collections import Counter

from shapely.geometry import LineString, Point
from shapely.prepared import prep

from ..crs import ground_length, utm_to_lonlat
from .model import MINOR_HIGHWAYS, Link, NodeInfo, RoadWay

MAX_SEG = 4096
ONEWAY_YES = {"yes", "true", "1"}
ONEWAY_REV = {"-1", "reverse"}


def link_id(way_id: int, seg: int, dir: int) -> int:
    assert 0 <= seg < MAX_SEG, f"way {way_id}: segment {seg} out of range"
    return way_id * 2 * MAX_SEG + seg * 2 + (0 if dir == 1 else 1)


def directions(tags: dict) -> list[int]:
    """Travel directions allowed along the way's node order."""
    ow = tags.get("oneway", "").lower()
    if ow in ONEWAY_REV:
        return [-1]
    if ow in ONEWAY_YES:
        return [1]
    if ow == "no":
        return [1, -1]
    if tags.get("junction") in ("roundabout", "circular") or tags.get("highway") == "motorway":
        return [1]
    return [1, -1]


def node_degrees(ways: list[RoadWay]) -> tuple[Counter, Counter]:
    """degree: segment ends meeting at each node; uses: ways touching each node."""
    degree, uses = Counter(), Counter()
    for w in ways:
        last = len(w.node_ids) - 1
        for i, n in enumerate(w.node_ids):
            degree[n] += 1 if i in (0, last) else 2
        for n in set(w.node_ids):
            uses[n] += 1
    return degree, uses


def split_points(w: RoadWay, degree: Counter, uses: Counter) -> list[int]:
    """Vertex indices where the way is cut into segments (always includes both ends)."""
    last = len(w.node_ids) - 1
    cuts = [0]
    for i in range(1, last):
        n = w.node_ids[i]
        if degree[n] >= 3 or uses[n] >= 2:
            cuts.append(i)
    cuts.append(last)
    return cuts


def _pieces(line: LineString, area, area_prep) -> list[LineString]:
    """Parts of `line` inside `area`, in the line's direction and order."""
    if area_prep.contains(line):
        return [line]
    if not area_prep.intersects(line):
        return []
    inter = line.intersection(area)
    parts = [g for g in getattr(inter, "geoms", [inter]) if isinstance(g, LineString) and g.length > 0]
    out = []
    for g in parts:
        a, b = line.project(Point(g.coords[0])), line.project(Point(g.coords[-1]))
        out.append((min(a, b), g if a <= b else LineString(g.coords[::-1])))
    return [g for _, g in sorted(out, key=lambda t: t[0])]


def _ground(grid_m: float, coords) -> float:
    mx, my = coords[len(coords) // 2]
    lon, lat = utm_to_lonlat(mx, my)
    return ground_length(grid_m, lon, lat)


def build_links(ways: list[RoadWay], area) -> tuple[list[Link], dict[int, NodeInfo]]:
    """Directed links for every way segment inside `area` (a polygon in EPSG:32643)."""
    degree, uses = node_degrees(ways)
    area_prep = prep(area)
    links: list[Link] = []
    nodes: dict[int, NodeInfo] = {}

    def add_node(nid: int, xy, boundary: bool) -> None:
        if nid not in nodes:
            d = 1 if boundary else degree[nid]
            nodes[nid] = NodeInfo(nid, xy[0], xy[1], d, d >= 3, boundary)

    for w in ways:
        cuts = split_points(w, degree, uses)
        dirs = directions(w.tags)
        minor = w.tags.get("highway") in MINOR_HIGHWAYS
        seg = 0
        for a, b in zip(cuts, cuts[1:]):
            coords = w.coords[a:b + 1]
            line = LineString(coords)
            if line.length == 0:
                continue
            for piece in _pieces(line, area, area_prep):
                pc = [tuple(c) for c in piece.coords]
                start_in = Point(pc[0]).distance(Point(coords[0])) < 1e-6
                end_in = Point(pc[-1]).distance(Point(coords[-1])) < 1e-6
                base = link_id(w.way_id, seg, 1)
                n_from = w.node_ids[a] if start_in else -base
                n_to = w.node_ids[b] if end_in else -(base + 1)
                add_node(n_from, pc[0], not start_in)
                add_node(n_to, pc[-1], not end_in)
                grid = piece.length
                ground = _ground(grid, pc)
                for d in dirs:
                    fn, tn, cc = (n_from, n_to, pc) if d == 1 else (n_to, n_from, pc[::-1])
                    links.append(Link(link_id(w.way_id, seg, d), w.way_id, seg, d, fn, tn,
                                      cc, grid, ground, minor, w.tags))
                seg += 1
    return links, nodes
