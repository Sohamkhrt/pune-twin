"""s03 step 4: merge nearby junction nodes into one junction (chowk) and draw its shape.

Additive only: links and nodes from steps 1 to 3 keep their ids and geometry. This step
adds a junction id per node, the junction polygon, and each link cut back to the polygon.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon

from .attrs import parse_layer
from .model import Link, NodeInfo

SETBACK_MARGIN_M = 1.0
MAX_SETBACK_SHARE = 0.45   # never cut back more than this share of an arm


def seed_nodes(nodes: dict[int, NodeInfo], links: list[Link]) -> set[int]:
    """Nodes where three or more non-minor road segment ends meet."""
    ends = Counter()
    for seg in {(l.way_id, l.seg): l for l in links if not l.is_minor}.values():
        ends[seg.from_node] += 1
        ends[seg.to_node] += 1
    return {n for n, c in ends.items() if c >= 3 and n in nodes}


def _level(tags: dict) -> int:
    """Vertical level of a road: its layer tag, or 1 for an untagged bridge, -1 for a tunnel."""
    v = parse_layer(tags.get("layer", ""))
    if v is not None:
        return v
    if tags.get("bridge", "no") != "no":
        return 1
    if tags.get("tunnel", "no") != "no":
        return -1
    return 0


def node_levels(links: list[Link]) -> dict[int, int]:
    """Highest level among the non-minor roads meeting at each node."""
    lv: dict[int, int] = {}
    for l in links:
        if not l.is_minor:
            for n in (l.from_node, l.to_node):
                lv[n] = max(lv.get(n, -99), _level(l.tags))
    return lv


def cluster(nodes: dict[int, NodeInfo], links: list[Link], merge_m: float) -> dict[int, int]:
    """node_id -> junction_id for every node. Seed nodes within merge_m on the same level
    (so a flyover junction never merges with the one below) share one junction, whose id is
    its smallest member node id; every other node is its own junction."""
    parent = {n: n for n in nodes}

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    seeds = sorted(seed_nodes(nodes, links))
    levels = node_levels(links)
    if seeds:
        pts = shapely.points([(nodes[n].x, nodes[n].y) for n in seeds])
        i, j = shapely.STRtree(pts).query(pts, predicate="dwithin", distance=merge_m)
        for a, b in zip(i, j):
            if a < b and levels.get(seeds[a], 0) == levels.get(seeds[b], 0):
                ra, rb = find(seeds[a]), find(seeds[b])
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
    return {n: find(n) for n in nodes}


def _arm_corners(arm: LineString, setback: float, half_w: float) -> tuple[Point, Point]:
    d = min(setback, arm.length * MAX_SETBACK_SHARE)
    p = arm.interpolate(d)
    a, b = arm.interpolate(max(0.0, d - 0.5)), arm.interpolate(min(arm.length, d + 0.5))
    dx, dy = b.x - a.x, b.y - a.y
    n = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / n * half_w, dx / n * half_w
    return Point(p.x + nx, p.y + ny), Point(p.x - nx, p.y - ny)


def shapes(clusters: dict[int, int], nodes: dict[int, NodeInfo], links: list[Link],
           widths: dict[int, float]) -> tuple[dict[int, Polygon], dict[int, LineString | None]]:
    """Junction polygons per seeded junction id, and every link cut back to them.
    `widths` is link_id -> carriageway width (step 2). A trimmed link is None when the
    junction polygons cover all of it."""
    seeds = seed_nodes(nodes, links)
    junctions = {clusters[n] for n in seeds}
    members: dict[int, list[int]] = defaultdict(list)
    for n, j in clusters.items():
        if j in junctions:
            members[j].append(n)

    # one arm per road segment end that leaves a junction
    arms: dict[int, list[tuple[LineString, float]]] = defaultdict(list)
    for l in {(l.way_id, l.seg): l for l in links}.values():
        jf, jt = clusters[l.from_node], clusters[l.to_node]
        if jf == jt and l.from_node != l.to_node:
            continue  # internal to one junction (a loop back to the same node has two arms)
        hw = widths.get(l.link_id, 6.0) / 2
        if jf in junctions:
            arms[jf].append((LineString(l.coords), hw))
        if jt in junctions:
            arms[jt].append((LineString(l.coords[::-1]), hw))

    polys: dict[int, Polygon] = {}
    for j in junctions:
        pts = [Point(nodes[n].x, nodes[n].y) for n in members[j]]
        corners: list[Point] = []
        js = arms.get(j, [])
        for k, (arm, hw) in enumerate(js):
            others = [o for i, (_, o) in enumerate(js) if i != k] or [hw]
            corners.extend(_arm_corners(arm, max(others) + SETBACK_MARGIN_M, hw))
        cx = float(np.mean([p.x for p in pts]))
        cy = float(np.mean([p.y for p in pts]))
        ring = sorted(corners, key=lambda p: math.atan2(p.y - cy, p.x - cx))
        poly = Polygon([(p.x, p.y) for p in ring]) if len(ring) >= 3 else Polygon()
        if poly.is_empty or not poly.is_valid or not all(poly.covers(p) for p in pts):
            poly = MultiPoint(corners + pts).convex_hull
            if poly.geom_type != "Polygon":
                poly = poly.buffer(3.0)
        polys[j] = poly

    trimmed: dict[int, LineString | None] = {}
    for l in links:
        jf, jt = clusters[l.from_node], clusters[l.to_node]
        line = LineString(l.coords)
        if jf == jt and jf in junctions and l.from_node != l.to_node:
            trimmed[l.link_id] = None
            continue
        geom = line
        for j in {jf, jt} & junctions:
            geom = geom.difference(polys[j])
        parts = [g for g in getattr(geom, "geoms", [geom]) if isinstance(g, LineString) and g.length > 0]
        trimmed[l.link_id] = max(parts, key=lambda g: g.length) if parts else None
    return polys, trimmed


def annotate(links: list[Link], clusters: dict[int, int],
             trimmed: dict[int, LineString | None]) -> dict[str, list]:
    """The step 4 link columns: from_junction, to_junction, internal, geometry_trimmed."""
    fj = [clusters[l.from_node] for l in links]
    tj = [clusters[l.to_node] for l in links]
    return {
        "from_junction": fj, "to_junction": tj,
        "internal": [a == b and l.from_node != l.to_node for a, b, l in zip(fj, tj, links)],
        "geometry_trimmed": [trimmed[l.link_id].wkb if trimmed.get(l.link_id) is not None else None
                             for l in links],
    }
