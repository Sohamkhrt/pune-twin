"""s05 crossings and joins."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import peds  # noqa: E402

X0, Y0 = 400000.0, 2000000.0


def way(oid, pts, **tags):
    return {"osm_id": oid, "tags": {"highway": "footway", **tags}, "coords": [(X0 + x, Y0 + y) for x, y in pts]}


def two_sidewalks():
    return [way(1, [(-50, 6), (50, 6)], footway="sidewalk"), way(2, [(-50, -6), (50, -6)], footway="sidewalk")]


def comps(g):
    parent = {n: n for n in g.nodes}

    def f(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    for e in g.edges:
        parent[f(e.from_node)] = f(e.to_node)
    return len({f(n) for n in g.nodes})


def test_crossing_end_snaps_to_sidewalk_within_12m():
    g = peds.build_mapped(two_sidewalks() + [way(3, [(0, 4), (0, -4)], footway="crossing")])
    assert comps(g) == 3
    n = peds.join_crossings(g)
    assert n == 2 and comps(g) == 1


def test_crossing_end_beyond_12m_stays_open():
    g = peds.build_mapped(two_sidewalks() + [way(3, [(0, 40), (0, 20)], footway="crossing")])
    assert peds.join_crossings(g) == 0


def test_snap_splits_target_edge_midpoint():
    g = peds.build_mapped([way(1, [(-50, 6), (50, 6)], footway="sidewalk"),
                           way(3, [(0, 2), (0, 5)], footway="crossing")])
    peds.join_crossings(g)
    assert len([e for e in g.edges if e.kind == "sidewalk"]) == 2
    assert [e.edge_id for e in g.edges] == list(range(1, len(g.edges) + 1))


def arms():
    return {7: [{"link_id": 70, "x0": X0, "y0": Y0, "x1": X0 + 15, "y1": Y0}]}


SIG = [{"junction_id": 7, "x": X0, "y": Y0}]


def test_generated_crossing_per_signalised_arm():
    g = peds.build_mapped(two_sidewalks())
    assert peds.generate_crossings(g, SIG, arms()) == 1
    e = [e for e in g.edges if e.kind == "crossing"][0]
    assert (e.src, e.signalised, e.road_link_id) == ("generated", True, 70) and comps(g) == 1


def test_mapped_crossing_within_20m_suppresses_generated():
    g = peds.build_mapped(two_sidewalks() + [way(3, [(25, 4), (25, -4)], footway="crossing")])
    assert peds.generate_crossings(g, SIG, arms()) == 0


def test_no_sidewalk_on_one_side_makes_no_crossing():
    g = peds.build_mapped([way(1, [(-50, 6), (50, 6)], footway="sidewalk")])
    assert peds.generate_crossings(g, SIG, arms()) == 0


def test_two_arms_within_20m_make_one_crossing():
    g = peds.build_mapped(two_sidewalks())
    a = {7: [{"link_id": 70, "x0": X0, "y0": Y0, "x1": X0 + 15, "y1": Y0},
             {"link_id": 71, "x0": X0, "y0": Y0, "x1": X0 + 25, "y1": Y0}]}
    assert peds.generate_crossings(g, SIG, a) == 1
