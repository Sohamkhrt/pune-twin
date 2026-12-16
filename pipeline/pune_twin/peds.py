"""s05 pedestrian graph: mapped ways, generated sidewalks and crossings, connectivity. No I/O."""
from __future__ import annotations

import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely
import shapely.ops
from shapely.geometry import LineString, Point

from pune_twin.roads.attrs import parse_layer, parse_width

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "ped_defaults.toml"
NODE_TOL_M = 0.3         # an endpoint this close to another way's line joins it
MIN_EDGE_M = 1e-3
CONNECTING = {"bridge", "subway", "steps", "elevator"}   # their ends join ways on other layers


@dataclass
class Edge:
    edge_id: int
    from_node: int
    to_node: int
    kind: str
    src: str                      # mapped, generated, connector
    osm_id: int | None
    road_link_id: int | None
    layer: int
    width_m: float
    length_ground_m: float
    step_free: bool
    signalised: bool
    coords: list[tuple[float, float]]


class Graph:
    def __init__(self, scale: float = 1.0, walk_width_m: float = 1.2):
        self.scale = scale               # grid / ground; edge ground length = grid length / scale
        self.walk_width_m = walk_width_m
        self.nodes: dict[int, tuple[float, float]] = {}
        self.edges: list[Edge] = []
        self._keys: dict[tuple[int, int], int] = {}

    def node_at(self, xy: tuple[float, float]) -> int:
        key = (round(xy[0] * 1000), round(xy[1] * 1000))
        for dx in (0, -1, 1):          # points a rounding step apart are the same node
            for dy in (0, -1, 1):
                hit = self._keys.get((key[0] + dx, key[1] + dy))
                if hit is not None:
                    return hit
        self._keys[key] = len(self._keys) + 1
        self.nodes[self._keys[key]] = (xy[0], xy[1])
        return self._keys[key]

    def add_edge(self, coords: list[tuple[float, float]], kind: str, src: str, *, osm_id: int | None = None,
                 road_link_id: int | None = None, layer: int = 0, width_m: float | None = None,
                 step_free: bool = True, signalised: bool = False) -> Edge | None:
        length = LineString(coords).length
        if length < MIN_EDGE_M:
            return None
        e = Edge(len(self.edges) + 1, self.node_at(coords[0]), self.node_at(coords[-1]), kind, src, osm_id,
                 road_link_id, layer, width_m if width_m is not None else self.walk_width_m,
                 length / self.scale, step_free, signalised, list(coords))
        self.edges.append(e)
        return e

    def node_layers(self) -> dict[int, set[int]]:
        """Layers of the edges touching each node."""
        out: dict[int, set[int]] = defaultdict(set)
        for e in self.edges:
            out[e.from_node].add(e.layer)
            out[e.to_node].add(e.layer)
        return out


def load_ped_defaults(path: Path = DEFAULTS_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def classify_way(tags: dict) -> tuple[str, bool] | None:
    """(kind, step_free) for a walkable OSM way, None if pedestrians do not use it."""
    hw = tags.get("highway")
    if hw not in ("footway", "path", "steps", "pedestrian", "corridor"):
        return None
    if tags.get("conveying") in ("yes", "forward", "backward", "reversible"):
        return "elevator", False
    if hw == "steps":
        return "steps", False
    if tags.get("bridge") not in (None, "no"):
        return "bridge", True
    if tags.get("tunnel") not in (None, "no"):
        return "subway", True
    if tags.get("footway") == "crossing" or (tags.get("crossing") not in (None, "no") and hw in ("footway", "path")):
        return "crossing", True
    if tags.get("footway") == "sidewalk":
        return "sidewalk", True
    if hw == "path":
        return "path", True
    return "footway", True


def _layer(tags: dict, kind: str) -> int:
    v = parse_layer(tags.get("layer", ""))
    return v if v is not None else 1 if kind == "bridge" else -1 if kind == "subway" else 0


def _width(tags: dict) -> float | None:
    w = parse_width(tags.get("width", ""))
    return w if w and w > 0 else None


def _insert(coords: list[tuple[float, float]], pt: tuple[float, float]) -> None:
    """Insert pt into the polyline after the segment it lies nearest (no-op if it is a vertex)."""
    if pt in coords:
        return
    best, at = float("inf"), 0
    p = Point(pt)
    for i in range(len(coords) - 1):
        d = LineString(coords[i:i + 2]).distance(p)
        if d < best:
            best, at = d, i
    coords.insert(at + 1, pt)


def build_mapped(ways: list[dict], scale: float = 1.0, walk_width_m: float = 1.2) -> Graph:
    """Graph of the mapped pedestrian ways. ways: {"osm_id", "tags", "coords"} in grid metres.

    Ways join at shared vertices and at endpoints within NODE_TOL_M of another way, on the same
    layer. Ends of bridges, subways, steps and elevators also join ways on other layers.
    """
    lines = []
    for w in ways:
        cls = classify_way(w["tags"])
        coords = [tuple(c) for i, c in enumerate(w["coords"]) if i == 0 or tuple(c) != tuple(w["coords"][i - 1])]
        if cls is None or len(coords) < 2 or LineString(coords).length < MIN_EDGE_M:
            continue
        kind, free = cls
        lines.append({"osm_id": w["osm_id"], "coords": coords, "kind": kind, "step_free": free,
                      "layer": _layer(w["tags"], kind), "width": _width(w["tags"])})
    g = Graph(scale, walk_width_m)
    if not lines:
        return g

    geoms = [LineString(l["coords"]) for l in lines]
    tree = shapely.STRtree(geoms)
    snaps: dict[tuple[int, int], tuple[float, float]] = {}
    inserts: list[tuple[int, tuple[float, float]]] = []
    for b, lb in enumerate(lines):
        for ei, end in ((0, 0), (1, -1)):
            p = Point(lb["coords"][end])
            best = None
            for a in tree.query(p.buffer(NODE_TOL_M)):
                a = int(a)
                if a == b or not (lines[a]["layer"] == lb["layer"] or lb["kind"] in CONNECTING):
                    continue
                d = geoms[a].distance(p)
                if d <= NODE_TOL_M and (best is None or d < best[0]):
                    best = (d, a)
            if best is None:
                continue
            a = best[1]
            q = geoms[a].interpolate(geoms[a].project(p))
            verts = [Point(c) for c in lines[a]["coords"]]
            v = min(verts, key=q.distance)
            tgt = (v.x, v.y) if v.distance(q) <= NODE_TOL_M else (q.x, q.y)
            snaps[(b, ei)] = tgt
            inserts.append((a, tgt))
    for (b, ei), tgt in snaps.items():
        lines[b]["coords"][0 if ei == 0 else -1] = tgt
    for a, tgt in inserts:
        _insert(lines[a]["coords"], tgt)

    uses: dict[tuple[int, int], list[tuple[int, bool]]] = defaultdict(list)
    for i, l in enumerate(lines):
        for k, c in enumerate(l["coords"]):
            uses[(round(c[0] * 1000), round(c[1] * 1000))].append((i, k in (0, len(l["coords"]) - 1)))
    for i, l in enumerate(lines):
        c = l["coords"]
        cut = [0]
        for k in range(1, len(c) - 1):
            for j, j_end in uses[(round(c[k][0] * 1000), round(c[k][1] * 1000))]:
                if j != i and (lines[j]["layer"] == l["layer"] or (j_end and lines[j]["kind"] in CONNECTING)):
                    cut.append(k)
                    break
        cut.append(len(c) - 1)
        for a, b in zip(cut, cut[1:]):
            g.add_edge(c[a:b + 1], l["kind"], "mapped", osm_id=l["osm_id"], layer=l["layer"],
                       width_m=l["width"], step_free=l["step_free"])
    return g


# --- generated sidewalks -----------------------------------------------------------------------

MAPPED_NEAR_M = 6.0     # a side with mapped walkway this close along its kerb gets no generated one
MIN_SIDEWALK_M = 3.0
SIDEWALK_KINDS = {"sidewalk", "footway", "path"}


def _side_wanted(tags: dict, side: str) -> bool:
    for key in (f"sidewalk:{side}", "sidewalk:both", "sidewalk"):
        v = tags.get(key)
        if v in ("no", "none"):
            return False
        if key == "sidewalk" and v in ("left", "right"):
            return v == side
        if v is not None:
            break
    return True


def generate_sidewalks(g: Graph, kerbs: list[dict], ways: dict[int, dict], defaults: dict) -> int:
    """Add a generated sidewalk beside each road kerb that has none mapped. Returns edges added.

    kerbs: {"way_id", "seg", "side" ("left"|"right" of travel), "coords"}; ways: way_id ->
    {"highway", "tags"}; defaults: parsed ped_defaults.toml.
    """
    mapped = [e for e in g.edges if e.kind in SIDEWALK_KINDS]
    geoms = [LineString(e.coords) for e in mapped]
    tree = shapely.STRtree(geoms) if geoms else None
    added = 0
    for k in kerbs:
        w = ways.get(k["way_id"])
        cls = defaults.get(w["highway"]) if w else None
        if not isinstance(cls, dict) or not cls.get("generate") or not _side_wanted(w["tags"], k["side"]):
            continue
        width = float(cls["sidewalk_width_m"])
        kerb = LineString(k["coords"])
        if kerb.length < MIN_SIDEWALK_M:
            continue
        line = kerb.offset_curve(width / 2 if k["side"] == "left" else -width / 2)
        if line.geom_type == "MultiLineString":
            line = max(line.geoms, key=lambda p: p.length)
        if line.geom_type != "LineString" or line.is_empty or line.length < MIN_SIDEWALK_M:
            continue
        if tree is not None:
            near = tree.query(line.buffer(MAPPED_NEAR_M))
            if len(near):
                cover = shapely.union_all([geoms[int(i)] for i in near]).buffer(MAPPED_NEAR_M)
                if line.intersection(cover).length > 0.5 * line.length:
                    continue
        if g.add_edge(list(line.coords), "sidewalk", "generated", width_m=width):
            added += 1
    return added


# --- crossings and joins -----------------------------------------------------------------------

CROSSING_SNAP_M = 12.0
CROSSING_SKIP_M = 20.0


class _Targets:
    """Nearest-edge lookup over a fixed set of edges; collects cuts and applies them together."""

    def __init__(self, g: Graph, kinds: set[str] | None = None, edges: list[Edge] | None = None):
        self.g = g
        self.edges = edges if edges is not None else [e for e in g.edges if e.kind in kinds]
        self.geoms = [LineString(e.coords) for e in self.edges]
        self.tree = shapely.STRtree(self.geoms) if self.geoms else None
        self.cuts: dict[int, list[tuple[float, float]]] = defaultdict(list)

    def nearest(self, xy, within: float, layers: set[int] | None = None):
        """(distance, edge index, point on edge) of the closest target edge, or None."""
        if self.tree is None:
            return None
        p = Point(xy)
        best = None
        for i in self.tree.query(p.buffer(within)):
            i = int(i)
            if layers is not None and self.edges[i].layer not in layers:
                continue
            d = self.geoms[i].distance(p)
            if d <= within and (best is None or d < best[0]):
                q = self.geoms[i].interpolate(self.geoms[i].project(p))
                best = (d, i, (q.x, q.y))
        return best

    def attach(self, i: int, q: tuple[float, float]) -> tuple[float, float]:
        """The node position to connect to on target edge i near q; registers a cut if needed."""
        pts = self.edges[i].coords
        for end in (pts[0], pts[-1], *self.cuts[i]):
            if Point(end).distance(Point(q)) <= NODE_TOL_M:
                return end
        self.cuts[i].append(q)
        return q

    def apply(self) -> None:
        """Split the target edges at the registered cuts (once, after all lookups)."""
        dead, new = set(), []
        for i, pts in self.cuts.items():
            e, geom = self.edges[i], self.geoms[i]
            at = sorted({round(geom.project(Point(p)), 6): p for p in pts}.items())
            coords, out, prev = list(e.coords), [], 0.0
            for d, p in at:
                piece = LineString(coords)
                head = shapely.ops.substring(piece, prev, d)
                out.append(list(head.coords))
                prev = d
            out.append(list(shapely.ops.substring(LineString(coords), prev, geom.length).coords))
            # make cut points exact vertices so both pieces share the node coordinate
            for k, (d, p) in enumerate(at):
                out[k][-1] = p
                out[k + 1][0] = p
            dead.add(e.edge_id)
            for pc in out:
                new.append((e, pc))
        self.g.edges = [x for x in self.g.edges if x.edge_id not in dead]
        for e, pc in new:
            self.g.add_edge(pc, e.kind, e.src, osm_id=e.osm_id, road_link_id=e.road_link_id, layer=e.layer,
                            width_m=e.width_m, step_free=e.step_free, signalised=e.signalised)
        renumber(self.g)


def renumber(g: Graph) -> None:
    for i, e in enumerate(g.edges, 1):
        e.edge_id = i


def _degree(g: Graph) -> dict[int, int]:
    deg: dict[int, int] = defaultdict(int)
    for e in g.edges:
        deg[e.from_node] += 1
        deg[e.to_node] += 1
    return deg


def join_crossings(g: Graph, snap_m: float = CROSSING_SNAP_M) -> int:
    """Connect each open end of a mapped crossing to the nearest walkway within snap_m."""
    deg = _degree(g)
    t = _Targets(g, SIDEWALK_KINDS)
    ops = []
    for e in g.edges:
        if e.kind != "crossing" or e.src != "mapped":
            continue
        for node, xy in ((e.from_node, e.coords[0]), (e.to_node, e.coords[-1])):
            if deg[node] > 1:
                continue
            hit = t.nearest(xy, snap_m)
            if hit is not None:
                ops.append((e, xy, t.attach(hit[1], hit[2])))
    t.apply()
    n = 0
    for e, xy, tgt in ops:
        if g.add_edge([xy, tgt], "footway", "connector", layer=e.layer):
            n += 1
    renumber(g)
    return n


def generate_crossings(g: Graph, signals: list[dict], arms: dict[int, list[dict]],
                       skip_m: float = CROSSING_SKIP_M, reach_m: float = CROSSING_SNAP_M) -> int:
    """A generated signalised crossing across each arm of a signalised junction.

    arms[junction_id]: {"link_id", "x0", "y0", "x1", "y1"}, the arm from the junction to a point
    on it; the crossing runs across the arm at (x1, y1) between the nearest walkway on each side.
    """
    crossings = [LineString(e.coords) for e in g.edges if e.kind == "crossing"]
    ctree = shapely.STRtree(crossings) if crossings else None
    t = _Targets(g, {"sidewalk"})
    ops = []
    made: list[Point] = []
    for s in signals:
        for a in arms.get(s["junction_id"], []):
            c = (a["x1"], a["y1"])
            if ctree is not None and len(ctree.query(Point(c).buffer(skip_m), predicate="intersects")):
                continue
            if any(m.distance(Point(c)) <= skip_m for m in made):
                continue
            dx, dy = a["x1"] - a["x0"], a["y1"] - a["y0"]
            sides: dict[int, tuple] = {}
            for i in (t.tree.query(Point(c).buffer(reach_m)) if t.tree is not None else []):
                i = int(i)
                q = t.geoms[i].interpolate(t.geoms[i].project(Point(c)))
                d = Point(c).distance(q)
                sgn = 1 if dx * (q.y - c[1]) - dy * (q.x - c[0]) > 0 else -1
                if d <= reach_m and (sgn not in sides or d < sides[sgn][0]):
                    sides[sgn] = (d, i, (q.x, q.y))
            if len(sides) == 2:
                ends = [t.attach(sides[k][1], sides[k][2]) for k in (1, -1)]
                ops.append((a["link_id"], ends))
                made.append(Point(c))
    t.apply()
    n = 0
    for link_id, (p, q) in ops:
        if g.add_edge([p, q], "crossing", "generated", road_link_id=link_id, signalised=True):
            n += 1
    renumber(g)
    return n


# --- connectivity ------------------------------------------------------------------------------

JOIN_M = 25.0


def _find(parent: dict, x):
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _components(g: Graph) -> dict[int, int]:
    parent = {n: n for n in g.nodes}
    for e in g.edges:
        parent[_find(parent, e.from_node)] = _find(parent, e.to_node)
    roots: dict[int, int] = {}
    return {n: roots.setdefault(_find(parent, n), len(roots) + 1) for n in g.nodes}


class _Barriers:
    """Road kerb lines; a connector that crosses one walks across a road, so it becomes a crossing edge."""

    def __init__(self, lines: list[list[tuple[float, float]]] | None):
        self.geoms = [LineString(c) for c in lines or [] if len(c) > 1]
        self.tree = shapely.STRtree(self.geoms) if self.geoms else None

    def blocks(self, p, q) -> bool:
        if self.tree is None:
            return False
        return len(self.tree.query(LineString([p, q]), predicate="intersects")) > 0


def _weld(g: Graph, comp: dict[int, int], join_m: float, barriers: _Barriers) -> int:
    """Join nearby nodes of different components with connector edges (shortest first, no cycles)."""
    ids = list(g.nodes)
    if len(ids) < 2:
        return 0
    pts = shapely.points([g.nodes[n] for n in ids])
    a, b = shapely.STRtree(pts).query(pts, predicate="dwithin", distance=join_m)
    keep = a < b
    a, b = a[keep], b[keep]
    compv = np.array([comp[n] for n in ids])
    differ = compv[a] != compv[b]                     # same-component pairs are the bulk and useless
    a, b = a[differ], b[differ]
    layers = g.node_layers()
    same = [bool(layers[ids[i]] & layers[ids[j]]) for i, j in zip(a, b)]   # never weld across layers
    a, b = a[same], b[same]
    over_road = np.array([barriers.blocks(g.nodes[ids[i]], g.nodes[ids[j]]) for i, j in zip(a, b)], dtype=bool)
    d = shapely.distance(pts[a], pts[b])
    parent = {c: c for c in set(comp.values())}
    n = 0
    for k in np.lexsort((d, over_road)):                  # walkway-to-walkway joins before road crossings
        ca, cb = _find(parent, comp[ids[a[k]]]), _find(parent, comp[ids[b[k]]])
        if ca != cb:
            parent[ca] = cb
            if g.add_edge([g.nodes[ids[a[k]]], g.nodes[ids[b[k]]]], "crossing" if over_road[k] else "footway",
                          "connector"):
                n += 1
    return n


def _node_crossings(g: Graph, comp: dict[int, int]) -> int:
    """Split edges of different components, on the same layer, where they cross without sharing a node."""
    if len(g.edges) < 2:
        return 0
    t = _Targets(g, edges=list(g.edges))
    ecomp = [comp[e.from_node] for e in t.edges]
    a, b = t.tree.query(np.array(t.geoms, dtype=object), predicate="intersects")
    n = 0
    for i, j in zip(a.tolist(), b.tolist()):
        if i >= j or ecomp[i] == ecomp[j] or t.edges[i].layer != t.edges[j].layer:
            continue
        inter = t.geoms[i].intersection(t.geoms[j])
        for p in getattr(inter, "geoms", [inter]):
            if p.geom_type == "Point":
                q = (p.x, p.y)
                t.attach(i, q)
                t.attach(j, q)
                n += 1
    t.apply()
    return n


def connect(g: Graph, join_m: float = JOIN_M, barriers: list[list[tuple[float, float]]] | None = None) -> dict:
    """Join components into one network where they come within join_m; flag dead ends.

    Nearby nodes are welded first, then each remaining component is attached to the nearest edge of
    another component (shortest first, never forming a cycle of components). A join that crosses a road
    kerb gets kind "crossing", any other join kind "footway", both with src "connector".

    Returns {"components": node -> component id (after joining), "dead_ends": set of node ids,
    "joined": connector edges added, "stranded": [{"component","edges","x","y"}]} where stranded lists the
    components still apart from the largest one.
    """
    comp = _components(g)
    if not g.edges:
        return {"components": comp, "dead_ends": set(), "joined": 0, "stranded": []}
    bar = _Barriers(barriers)
    _node_crossings(g, comp)
    comp = _components(g)
    joined = _weld(g, comp, join_m, bar)
    comp = _components(g)
    ids = list(g.nodes)
    t = _Targets(g, edges=list(g.edges))
    pts = shapely.points([g.nodes[n] for n in ids])
    ni, ei = t.tree.query(pts, predicate="dwithin", distance=join_m)
    ecomp = np.array([comp[e.from_node] for e in t.edges])
    ncomp = np.array([comp[n] for n in ids])
    layers = g.node_layers()
    ok = np.array([ncomp[i] != ecomp[j] and t.edges[j].layer in layers[ids[i]] for i, j in zip(ni, ei)], dtype=bool)
    ni, ei = ni[ok], ei[ok]
    foot, q = [], []
    for i, j in zip(ni, ei):
        along = t.geoms[j].project(pts[i])
        q.append(t.geoms[j].interpolate(along))
        foot.append((q[-1].x, q[-1].y))
    d = np.array([pts[i].distance(qq) for i, qq in zip(ni, q)])
    over = np.array([bar.blocks(g.nodes[ids[i]], f) for i, f in zip(ni, foot)], dtype=bool)
    parent = {c: c for c in set(comp.values())}
    ops = []
    for k in np.lexsort((d, over)):
        ca, cb = _find(parent, int(ncomp[ni[k]])), _find(parent, int(ecomp[ei[k]]))
        if ca != cb:
            parent[ca] = cb
            ops.append((g.nodes[ids[ni[k]]], t.attach(int(ei[k]), foot[k]), bool(over[k])))
    t.apply()
    joined += sum(1 for a, b, crossing in ops if g.add_edge([a, b], "crossing" if crossing else "footway", "connector"))
    renumber(g)
    deg = _degree(g)
    ends = {n for n in g.nodes if deg[n] == 1}
    comp = _components(g)
    length: dict[int, float] = defaultdict(float)
    count: dict[int, int] = defaultdict(int)
    first: dict[int, int] = {}
    for e in g.edges:
        c = comp[e.from_node]
        length[c] += e.length_ground_m
        count[c] += 1
        first.setdefault(c, e.from_node)
    main = max(length, key=length.get)
    stranded = [{"component": c, "edges": count[c], "x": g.nodes[first[c]][0], "y": g.nodes[first[c]][1]}
                for c in sorted(length) if c != main]
    return {"components": comp, "dead_ends": ends, "joined": joined, "stranded": stranded}
