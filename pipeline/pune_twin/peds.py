"""s05 pedestrian graph: mapped ways, generated sidewalks and crossings, connectivity. No I/O."""
from __future__ import annotations

import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import shapely
from shapely.geometry import LineString, Point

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
        if key not in self._keys:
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
    if tags.get("footway") == "crossing" or ("crossing" in tags and hw in ("footway", "path")):
        return "crossing", True
    if tags.get("footway") == "sidewalk":
        return "sidewalk", True
    if hw == "path":
        return "path", True
    return "footway", True


def _layer(tags: dict, kind: str) -> int:
    try:
        return int(float(tags["layer"]))
    except (KeyError, ValueError):
        return 1 if kind == "bridge" else -1 if kind == "subway" else 0


def _width(tags: dict) -> float | None:
    try:
        w = float(str(tags["width"]).split()[0])
    except (KeyError, ValueError, IndexError):
        return None
    return w if w > 0 else None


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
            if best is None or best[0] == 0.0:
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
