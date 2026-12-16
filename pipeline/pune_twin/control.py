"""s04 traffic controls: attach OSM control nodes to links, infer missing junction signals,
and give every signal a default phase plan.

Works on plain records read from the s03 output, so it never rebuilds the road network.
Grid metres (EPSG:32643) throughout; offsets along a link are ground metres.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

import shapely
from shapely.geometry import LineString, Point

ON_WAY_M = 0.5          # a node that is a way vertex lies on that way's link within this distance
SNAP_M = 10.0           # a node on no road way snaps to the nearest main link within this
SIGNAL_REACH_M = 40.0   # a signal this far upstream of a junction still controls it
BEARING_TAIL_M = 20.0   # approach bearing taken over the last 20 m before the junction
OPPOSING_TOL_DEG = 35.0 # approaches 180 +- this apart run in the same phase
MAX_PHASES = 4
AMBER_S, ALL_RED_S, MIN_GREEN_S = 3, 2, 10
MAJOR = {"trunk", "primary", "secondary"}
CALMING = {"bump", "hump", "table", "cushion", "rumble_strip", "yes"}


@dataclass
class CLink:
    link_id: int
    way_id: int
    seg: int
    dir: int
    from_node: int
    to_node: int
    coords: list[tuple[float, float]]      # in the direction of travel
    length_grid_m: float
    length_ground_m: float
    highway: str
    is_minor: bool
    lanes: int = 1
    roundabout: bool = False
    from_junction: int | None = None
    to_junction: int | None = None
    internal: bool = False
    name: str | None = None

    @property
    def scale(self) -> float:
        return self.length_ground_m / self.length_grid_m if self.length_grid_m else 1.0


@dataclass
class Control:
    control_id: int          # OSM node id; negative = inferred (minus the junction id)
    kind: str                # signal, crossing, calming, stop, give_way, level_crossing, toll
    subtype: str | None
    link_id: int
    offset_m: float          # ground metres from the link start, along travel
    x: float
    y: float
    src: str                 # osm, snapped, inferred
    junction_id: int | None = None
    tags: dict = field(default_factory=dict)


def classify(tags: dict) -> tuple[str, str | None] | None:
    """(kind, subtype) for an OSM control node, or None if it is not a traffic control here."""
    hw = tags.get("highway")
    if hw == "traffic_signals":
        return "signal", None
    if hw == "crossing" or (hw is None and "crossing" in tags):
        return "crossing", tags.get("crossing", "unknown")
    if tags.get("traffic_calming") in CALMING:
        return "calming", tags["traffic_calming"]
    if hw in ("stop", "give_way"):
        return hw, None
    if tags.get("railway") == "level_crossing":
        return "level_crossing", None
    if tags.get("barrier") == "toll_booth":
        return "toll", None
    return None


def _direction(tags: dict) -> int | None:
    """+1 / -1 if the control applies to one direction of the way only, else None."""
    for k in ("direction", "traffic_signals:direction", "traffic_calming:direction"):
        v = tags.get(k)
        if v == "forward":
            return 1
        if v == "backward":
            return -1
    return None


def attach(nodes: list[dict], links: list[CLink], way_nodes: dict[int, set[int]],
           junction_of: dict[int, int], junction_ids: set[int]) -> tuple[list[Control], list[dict]]:
    """Controls on links, and the control nodes that could not be attached.

    nodes: {"osm_id", "tags", "x", "y"}. way_nodes: way_id -> its OSM node ids.
    junction_of: node_id -> junction_id (from nodes.parquet). junction_ids: real junctions.
    """
    by_way: dict[int, list[CLink]] = defaultdict(list)
    for l in links:
        by_way[l.way_id].append(l)
    ways_of: dict[int, list[int]] = defaultdict(list)
    for w, ns in way_nodes.items():
        if w in by_way:
            for n in ns:
                ways_of[n].append(w)
    geom = {l.link_id: LineString(l.coords) for l in links}
    ends_of = {w: {o.to_node for o in ls} for w, ls in by_way.items()}
    main = [l for l in links if not l.is_minor]
    tree = shapely.STRtree([geom[l.link_id] for l in main])

    out, unattached = [], []
    for nd in nodes:
        kc = classify(nd["tags"])
        if kc is None:
            continue
        kind, sub = kc
        p = Point(nd["x"], nd["y"])
        want = _direction(nd["tags"])
        hits: list[tuple[CLink, str]] = []
        for w in ways_of.get(nd["osm_id"], []):
            for l in by_way[w]:
                if l.from_node == nd["osm_id"] and nd["osm_id"] in ends_of[w]:
                    continue   # at a split node: the link ending here carries it, not the one leaving
                if geom[l.link_id].distance(p) <= ON_WAY_M:
                    hits.append((l, "osm"))
        if not hits:
            i = tree.query_nearest(p, max_distance=SNAP_M)
            if len(i):
                near = main[int(i[0])]
                hits = [(l, "snapped") for l in by_way[near.way_id] if l.seg == near.seg]
        if want is not None:
            hits = [(l, s) for l, s in hits if l.dir == want]
        if not hits:
            unattached.append({**nd, "kind": kind})
            continue
        for l, src in hits:
            off = geom[l.link_id].project(p) * l.scale
            c = Control(nd["osm_id"], kind, sub, l.link_id, off, nd["x"], nd["y"], src, tags=nd["tags"])
            if kind == "signal":
                c.junction_id = _signal_junction(nd["osm_id"], l, off, junction_of, junction_ids)
                c.subtype = "junction" if c.junction_id is not None else "midblock"
            out.append(c)
    return out, unattached


def _signal_junction(node_id: int, l: CLink, offset_m: float, junction_of: dict[int, int],
                     junction_ids: set[int]) -> int | None:
    j = junction_of.get(node_id)
    if j in junction_ids:
        return j
    if (l.to_junction in junction_ids and l.length_ground_m - offset_m <= SIGNAL_REACH_M
            and offset_m >= l.length_ground_m / 2):   # nearer the far end; else it belongs to the near one
        return l.to_junction
    return None


def approaches(links: list[CLink]) -> dict[int, list[CLink]]:
    """junction_id -> main-road links entering it from outside."""
    out: dict[int, list[CLink]] = defaultdict(list)
    for l in links:
        if not l.is_minor and not l.internal and l.to_junction is not None:
            out[l.to_junction].append(l)
    return out


def infer_signals(links: list[CLink], junction_ids: set[int], signalled: set[int]) -> list[Control]:
    """A signal at each unsignalled junction where two different trunk/primary/secondary roads
    meet: 3+ major arms carrying 2+ road names (an unnamed way counts as its own road), no
    roundabout and no motorway arm, and the entering traffic needs 2+ phases.
    One control per approach, at the stop line."""
    arms: dict[int, dict[tuple[int, int], CLink]] = defaultdict(dict)
    for l in links:
        if l.is_minor or l.internal:
            continue
        for j in (l.from_junction, l.to_junction):
            if j is not None:
                arms[j].setdefault((l.way_id, l.seg), l)
    appr = approaches(links)
    out = []
    for j in sorted(junction_ids - signalled):
        a = list(arms.get(j, {}).values())
        major = [l for l in a if l.highway in MAJOR]
        if len(major) < 3 or len({l.name or ("way", l.way_id) for l in major}) < 2:
            continue
        if any(l.roundabout or l.highway.startswith("motorway") for l in a):
            continue
        if len(group_phases(appr.get(j, []))) < 2:
            continue   # traffic enters from one road only (one-way arms): nothing to separate
        for l in appr[j]:
            x, y = l.coords[-1]
            out.append(Control(-j, "signal", "junction", l.link_id, l.length_ground_m, x, y,
                               "inferred", junction_id=j))
    return out


def bearing(l: CLink) -> float:
    """Compass bearing (degrees, 0 = north) of the link's last 20 m."""
    g = LineString(l.coords)
    a = g.interpolate(max(0.0, g.length - BEARING_TAIL_M))
    b = g.interpolate(g.length)
    return math.degrees(math.atan2(b.x - a.x, b.y - a.y)) % 360


def _gap(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def group_phases(appr: list[CLink]) -> list[list[CLink]]:
    """Opposing approaches share a phase; at most MAX_PHASES phases."""
    rest = sorted(appr, key=lambda l: -l.lanes)
    phases: list[list[CLink]] = []
    while rest:
        a = rest.pop(0)
        best = min(rest, key=lambda o: abs(180 - _gap(bearing(a), bearing(o))), default=None)
        if best is not None and abs(180 - _gap(bearing(a), bearing(best))) <= OPPOSING_TOL_DEG:
            rest.remove(best)
            phases.append([a, best])
        else:
            phases.append([a])
    while len(phases) > MAX_PHASES:
        small = min(phases, key=lambda p: sum(l.lanes for l in p))
        phases.remove(small)
        b = bearing(small[0])
        tgt = min(phases, key=lambda p: min(_gap(b, bearing(l)) % 180 for l in p))
        tgt.extend(small)
    return phases


def cycle_for(links: list[CLink]) -> int:
    hw = {l.highway for l in links}
    if hw & {"trunk", "primary"}:
        return 120
    if "secondary" in hw:
        return 90
    return 60


def timings(weights: list[float], cycle: int) -> tuple[int, list[int]]:
    """(cycle, green seconds per phase): greens split by weight, at least MIN_GREEN_S each,
    and green + amber + all-red over all phases sums exactly to the cycle."""
    n = len(weights)
    lost = n * (AMBER_S + ALL_RED_S)
    cycle = max(cycle, lost + n * MIN_GREEN_S)
    spare = cycle - lost - n * MIN_GREEN_S
    tot = sum(weights) or n
    greens = [MIN_GREEN_S + int(spare * (w or 1) / tot) for w in weights]
    greens[0] += cycle - lost - sum(greens)
    return cycle, greens


@dataclass
class Controller:
    controller_id: int
    junction_id: int | None
    src: str
    x: float
    y: float
    cycle_s: int
    phases: list[dict]     # phase, start_s, green_s, amber_s, all_red_s, approach_links


def plan_junction(j: int, appr: list[CLink], src: str, x: float, y: float) -> Controller:
    groups = group_phases(appr)
    cycle, greens = timings([sum(l.lanes for l in g) for g in groups], cycle_for(appr))
    phases, t = [], 0
    for i, (g, gr) in enumerate(zip(groups, greens)):
        phases.append({"phase": i + 1, "start_s": t, "green_s": gr, "amber_s": AMBER_S,
                       "all_red_s": ALL_RED_S, "approach_links": [l.link_id for l in g]})
        t += gr + AMBER_S + ALL_RED_S
    return Controller(j, j, src, x, y, cycle, phases)


def plan_midblock(c: Control, link_ids: list[int]) -> Controller:
    """Pedestrian signal: road 40 s green, then walk 15 s (60 s cycle with clearances)."""
    road = {"phase": 1, "start_s": 0, "green_s": 40, "amber_s": AMBER_S, "all_red_s": ALL_RED_S,
            "approach_links": link_ids}
    walk = {"phase": 2, "start_s": 45, "green_s": 10, "amber_s": AMBER_S, "all_red_s": ALL_RED_S,
            "approach_links": []}
    return Controller(c.control_id, None, c.src, c.x, c.y, 60, [road, walk])


def controllers(controls: list[Control], links: list[CLink],
                centroids: dict[int, tuple[float, float]]) -> list[Controller]:
    """One controller per signalised junction and one per mid-block signal node."""
    appr = approaches(links)
    out, done = [], set()
    mid: dict[int, list[Control]] = defaultdict(list)
    for c in controls:
        if c.kind != "signal":
            continue
        if c.junction_id is None:
            mid[c.control_id].append(c)
        elif c.junction_id not in done and appr.get(c.junction_id):
            done.add(c.junction_id)
            src = "inferred" if c.src == "inferred" else "osm"
            x, y = centroids.get(c.junction_id, (c.x, c.y))
            out.append(plan_junction(c.junction_id, appr[c.junction_id], src, x, y))
    for cs in mid.values():
        out.append(plan_midblock(cs[0], [c.link_id for c in cs]))
    return out
