"""s04 controls: attach, infer signals, phase plans."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import control as c  # noqa: E402
from pune_twin.control import CLink  # noqa: E402

X0, Y0 = 400000.0, 2000000.0


def mk(lid, way, seg, d, a, b, pa, pb, hw="primary", lanes=2, fj=None, tj=None, **kw):
    coords = [pa, pb] if d == 1 else [pb, pa]
    fn, tn = (a, b) if d == 1 else (b, a)
    ln = ((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2) ** 0.5
    return CLink(lid, way, seg, d, fn, tn, coords, ln, ln, hw, hw in ("service", "track"), lanes,
                 from_junction=fj, to_junction=tj, **kw)


def two_way(lid, way, a, b, pa, pb, ja=None, jb=None, **kw):
    """Both directions of a segment from node a at pa to node b at pb."""
    return [mk(lid, way, 0, 1, a, b, pa, pb, fj=ja, tj=jb, **kw),
            mk(lid + 1, way, 0, -1, a, b, pa, pb, fj=jb, tj=ja, **kw)]


def cross(hw=("primary", "primary"), arms=4):
    """A junction J=100 at (X0, Y0) with arms 200 m long: E, W (hw[0]), N, S (hw[1])."""
    J, ends = 100, [(X0 + 200, Y0), (X0 - 200, Y0), (X0, Y0 + 200), (X0, Y0 - 200)]
    links = []
    for i, e in enumerate(ends[:arms]):
        links += two_way(10 * (i + 1), i + 1, J, 900 + i, (X0, Y0), e, ja=J, jb=None,
                         hw=hw[0] if i < 2 else hw[1])
    return links


def node(nid, x, y, **tags):
    return {"osm_id": nid, "tags": tags, "x": x, "y": y}


# --- classify ---------------------------------------------------------------

@pytest.mark.parametrize("tags,want", [
    ({"highway": "traffic_signals"}, ("signal", None)),
    ({"highway": "crossing", "crossing": "marked"}, ("crossing", "marked")),
    ({"crossing": "unmarked"}, ("crossing", "unmarked")),
    ({"traffic_calming": "table"}, ("calming", "table")),
    ({"railway": "level_crossing"}, ("level_crossing", None)),
    ({"barrier": "toll_booth"}, ("toll", None)),
    ({"barrier": "gate"}, None),
    ({"highway": "bus_stop"}, None),
])
def test_classify(tags, want):
    assert c.classify(tags) == want


# --- attach -----------------------------------------------------------------

def test_node_on_way_attaches_both_directions_with_offset():
    links = two_way(1, 7, 1, 2, (X0, Y0), (X0 + 100, Y0))
    cs, un = c.attach([node(5, X0 + 30, Y0, traffic_calming="bump")], links, {7: {1, 5, 2}}, {}, set())
    assert not un
    off = {x.link_id: round(x.offset_m) for x in cs}
    assert off == {1: 30, 2: 70}
    assert {x.src for x in cs} == {"osm"}


def test_direction_forward_keeps_one_direction():
    links = two_way(1, 7, 1, 2, (X0, Y0), (X0 + 100, Y0))
    cs, _ = c.attach([node(5, X0 + 30, Y0, highway="stop", direction="backward")], links,
                     {7: {1, 5, 2}}, {}, set())
    assert [x.link_id for x in cs] == [2]


def test_node_off_way_snaps_within_10m_only():
    links = two_way(1, 7, 1, 2, (X0, Y0), (X0 + 100, Y0))
    near = node(5, X0 + 50, Y0 + 6, highway="crossing")
    far = node(6, X0 + 50, Y0 + 25, highway="crossing")
    cs, un = c.attach([near, far], links, {7: {1, 2}}, {}, set())
    assert {x.control_id for x in cs} == {5} and {x.src for x in cs} == {"snapped"}
    assert [u["osm_id"] for u in un] == [6]


def test_minor_links_are_not_snap_targets():
    links = two_way(1, 7, 1, 2, (X0, Y0), (X0 + 100, Y0), hw="service")
    _, un = c.attach([node(5, X0 + 50, Y0 + 3, highway="crossing")], links, {7: {1, 2}}, {}, set())
    assert len(un) == 1


def test_signal_at_split_node_goes_to_entering_links_only():
    links = cross()
    J = 100
    way_nodes = {i: {J, 900 + i - 1} for i in range(1, 5)}
    cs, _ = c.attach([node(J, X0, Y0, highway="traffic_signals")], links, way_nodes, {J: J}, {J})
    assert {x.link_id for x in cs} == {l.link_id for l in links if l.to_node == J}
    assert {x.junction_id for x in cs} == {J} and {x.subtype for x in cs} == {"junction"}


def test_signal_upstream_within_40m_controls_junction_else_midblock():
    links = cross()
    J = 100
    east_in = [l for l in links if l.way_id == 1 and l.to_node == J][0]
    way_nodes = {1: {J, 900, 50, 51}}
    near = node(50, X0 + 30, Y0, highway="traffic_signals", direction="backward")
    far = node(51, X0 + 120, Y0, highway="traffic_signals", direction="backward")
    cs, _ = c.attach([near, far], links, way_nodes, {}, {J})
    by = {x.control_id: x for x in cs}
    assert by[50].link_id == east_in.link_id and by[50].junction_id == J
    assert by[51].junction_id is None and by[51].subtype == "midblock"


# --- infer ------------------------------------------------------------------

def test_infer_major_cross():
    inf = c.infer_signals(cross(), {100}, set())
    assert len(inf) == 4 and {x.src for x in inf} == {"inferred"}
    assert all(x.control_id == -100 for x in inf)


def test_infer_skips_signalled_minor_t_roundabout_motorway():
    assert not c.infer_signals(cross(), {100}, {100})
    assert not c.infer_signals(cross(hw=("residential", "residential")), {100}, set())
    assert not c.infer_signals(cross(arms=2), {100}, set())
    links = cross()
    links[0].roundabout = True
    assert not c.infer_signals(links, {100}, set())
    assert not c.infer_signals(cross(hw=("primary", "motorway")), {100}, set())


def test_infer_skips_when_traffic_enters_from_one_road_only():
    # N and S arms are one-way away from the junction: only E-W traffic enters -> 1 phase
    links = [l for l in cross() if not (l.way_id in (3, 4) and l.to_junction == 100)]
    assert not c.infer_signals(links, {100}, set())


def test_infer_needs_two_different_major_roads():
    # E-W primary through road + N-S residential: only 2 major arms -> no signal
    assert not c.infer_signals(cross(hw=("primary", "residential")), {100}, set())
    # primary T-junction where all 3 major arms are one named road -> no signal
    links = cross(arms=3)
    for l in links:
        l.name = "FC Road"
    assert not c.infer_signals(links, {100}, set())
    # primary road meets a named secondary -> signal
    for l in links:
        if l.way_id == 3:
            l.name, l.highway = "JM Road", "secondary"
    assert c.infer_signals(links, {100}, set())


# --- phases -----------------------------------------------------------------

def test_cross_pairs_opposing_approaches():
    appr = c.approaches(cross())[100]
    ph = c.group_phases(appr)
    assert len(ph) == 2
    for p in ph:
        assert len(p) == 2
        assert abs(180 - c._gap(c.bearing(p[0]), c.bearing(p[1]))) < 1


def test_t_junction_three_approaches_two_phases():
    ph = c.group_phases(c.approaches(cross(arms=3))[100])
    assert sorted(len(p) for p in ph) == [1, 2]


def test_many_arms_capped_at_four_phases():
    J, links = 100, []
    for i in range(6):
        a = math.radians(i * 60 + 10 * (i % 2))
        e = (X0 + 200 * math.sin(a), Y0 + 200 * math.cos(a))
        links += two_way(10 * (i + 1), i + 1, J, 900 + i, (X0, Y0), e, ja=J)
    ph = c.group_phases(c.approaches(links)[J])
    assert len(ph) <= c.MAX_PHASES
    assert sum(len(p) for p in ph) == 6


@pytest.mark.parametrize("weights,cycle", [([4, 4], 120), ([1, 3, 2], 90), ([1, 1, 1, 1], 60), ([5], 60)])
def test_timings_sum_to_cycle_and_min_green(weights, cycle):
    cy, g = c.timings(weights, cycle)
    assert sum(g) + len(g) * (c.AMBER_S + c.ALL_RED_S) == cy
    assert min(g) >= c.MIN_GREEN_S


def test_controllers_one_per_junction_and_midblock():
    links = cross()
    inf = c.infer_signals(links, {100}, set())
    mid = c.Control(77, "signal", "midblock", links[0].link_id, 50, X0 + 50, Y0, "osm")
    ctl = c.controllers(inf + [mid], links, {100: (X0, Y0)})
    assert sorted(k.controller_id for k in ctl) == [77, 100]
    j = [k for k in ctl if k.controller_id == 100][0]
    assert j.cycle_s == 120 and j.src == "inferred"
    assert sorted(x for p in j.phases for x in p["approach_links"]) == \
        sorted(l.link_id for l in links if l.to_junction == 100)
    last = j.phases[-1]
    assert last["start_s"] + last["green_s"] + last["amber_s"] + last["all_red_s"] == j.cycle_s


# --- coverage and pilot budget ------------------------------------------------

def test_coverage_counts_each_node_once_and_shares_inferred():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
    from scripts.s04_control import coverage
    links = cross()
    cs = [c.Control(5, "crossing", "marked", l.link_id, 10, X0 + 10, Y0 + 10, "osm") for l in links[:2]]
    ks = [c.Controller(100, 100, "inferred", X0 + 1, Y0 + 1, 120, []),
          c.Controller(101, 101, "osm", X0 + 2, Y0 + 2, 90, []),
          c.Controller(77, None, "osm", X0 + 3, Y0 + 3, 60, [])]
    (cell,) = coverage(cs, ks)
    assert cell["crossings"] == 1 and cell["signal_junctions"] == 2
    assert cell["share_inferred"] == pytest.approx(0.5)


@pytest.mark.slow
def test_s04_pilot_under_budget():
    import subprocess
    import time
    from pune_twin import config
    repo = Path(__file__).resolve().parents[1]
    if not (config.area_dir("pilot") / "roads" / "junctions.parquet").exists():
        pytest.skip("needs data/pilot/roads (run s03_roads --area pilot --step 5)")
    t0 = time.time()
    r = subprocess.run([sys.executable, "-m", "scripts.s04_control", "--area", "pilot"],
                       cwd=repo / "pipeline", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert time.time() - t0 < 60
