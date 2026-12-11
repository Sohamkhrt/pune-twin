"""s03 step 4: junction clusters (chowks) and junction shapes."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

from shapely.geometry import LineString, Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin.roads.attrs import assign, load_defaults  # noqa: E402
from pune_twin.roads.junctions import annotate, cluster, shapes  # noqa: E402
from pune_twin.roads.model import RoadWay  # noqa: E402
from pune_twin.roads.topology import build_links  # noqa: E402

X0, Y0 = 400000.0, 2000000.0
AREA = box(X0 - 1000, Y0 - 1000, X0 + 1000, Y0 + 1000)
PRI = {"highway": "primary"}
PRI1 = {"highway": "primary", "oneway": "yes", "lanes": "2"}
DEF = load_defaults()


def P(dx, dy):
    return (X0 + dx, Y0 + dy)


def build(ways):
    links, nodes = build_links(ways, AREA)
    by_way = {w.way_id: w for w in ways}
    widths = {l.link_id: assign(l, by_way[l.way_id], DEF)["width_m"] for l in links}
    return links, nodes, widths


def dual_chowk():
    h = 7.5
    ways = [RoadWay(1, [10, 1, 2, 11], [P(-100, h), P(-h, h), P(h, h), P(100, h)], PRI1),
            RoadWay(2, [12, 3, 4, 13], [P(100, -h), P(h, -h), P(-h, -h), P(-100, -h)], PRI1),
            RoadWay(3, [14, 1, 4, 15], [P(-h, 100), P(-h, h), P(-h, -h), P(-h, -100)], PRI1),
            RoadWay(4, [16, 3, 2, 17], [P(h, -100), P(h, -h), P(h, h), P(h, 100)], PRI1)]
    return build(ways)


def t_junction():
    ways = [RoadWay(1, [1, 2, 3], [P(-100, 0), P(0, 0), P(100, 0)], PRI),
            RoadWay(2, [2, 4], [P(0, 0), P(0, -100)], PRI)]
    return build(ways)


def test_dual_carriageway_chowk_is_one_cluster():
    links, nodes, _ = dual_chowk()
    c = cluster(nodes, links, 20)
    assert c[1] == c[2] == c[3] == c[4] == 1


def test_nodes_25m_apart_stay_separate():
    ways = [RoadWay(1, [1, 2, 3, 4], [P(-100, 0), P(0, 0), P(25, 0), P(125, 0)], PRI),
            RoadWay(2, [2, 5], [P(0, 0), P(0, -100)], PRI), RoadWay(3, [3, 6], [P(25, 0), P(25, 100)], PRI)]
    links, nodes, _ = build(ways)
    c = cluster(nodes, links, 20)
    assert c[2] != c[3]


def test_minor_links_do_not_seed_clusters():
    ways = [RoadWay(1, [1, 2, 3, 4], [P(-100, 0), P(0, 0), P(10, 0), P(110, 0)], PRI),
            RoadWay(2, [2, 5], [P(0, 0), P(0, -100)], PRI),
            RoadWay(3, [3, 6], [P(10, 0), P(10, 100)], {"highway": "service"})]
    links, nodes, _ = build(ways)
    c = cluster(nodes, links, 20)
    assert c[2] != c[3]


def test_internal_links_flagged():
    links, nodes, widths = dual_chowk()
    c = cluster(nodes, links, 20)
    cols = annotate(links, c, shapes(c, nodes, links, widths)[1])
    internal = {(l.from_node, l.to_node) for l, i in zip(links, cols["internal"]) if i}
    assert internal == {(1, 2), (3, 4), (1, 4), (3, 2)}


def test_trimmed_links_end_at_polygon_edge():
    links, nodes, widths = t_junction()
    c = cluster(nodes, links, 20)
    polys, trimmed = shapes(c, nodes, links, widths)
    poly = polys[c[2]]
    for l in links:
        t = trimmed[l.link_id]
        end = Point(t.coords[-1]) if l.to_node == 2 else Point(t.coords[0])
        assert poly.boundary.distance(end) < 1e-6
        assert t.intersection(poly).length < 1e-6
        assert t.length < LineString(l.coords).length


def test_t_junction_polygon_covers_node_and_is_valid():
    links, nodes, widths = t_junction()
    c = cluster(nodes, links, 20)
    poly = shapes(c, nodes, links, widths)[0][c[2]]
    assert poly.is_valid and poly.contains(Point(P(0, 0)))
    assert 50 < poly.area < 1000


def test_earlier_columns_unchanged():
    links, nodes, widths = dual_chowk()
    before = copy.deepcopy([(l.link_id, l.from_node, l.to_node, l.coords) for l in links])
    c = cluster(nodes, links, 20)
    annotate(links, c, shapes(c, nodes, links, widths)[1])
    assert [(l.link_id, l.from_node, l.to_node, l.coords) for l in links] == before


def test_flyover_junction_does_not_merge_with_ground_junction():
    fly = {"highway": "primary", "bridge": "yes", "layer": "1"}
    ways = [RoadWay(1, [1, 2, 3], [P(-100, 0), P(0, 0), P(100, 0)], PRI),
            RoadWay(2, [2, 4], [P(0, 0), P(0, -100)], PRI),
            RoadWay(3, [5, 6, 7], [P(-100, 10), P(5, 10), P(100, 10)], fly),
            RoadWay(4, [6, 8], [P(5, 10), P(5, 100)], fly)]
    links, nodes, _ = build(ways)
    c = cluster(nodes, links, 20)
    assert c[2] != c[6]


def test_bad_layer_tag_does_not_crash_clustering():
    ways = [RoadWay(1, [1, 2, 3], [P(-100, 0), P(0, 0), P(100, 0)], {"highway": "primary", "layer": "--1"}),
            RoadWay(2, [2, 4], [P(0, 0), P(0, -100)], PRI)]
    links, nodes, _ = build(ways)
    cluster(nodes, links, 20)


def test_loop_back_to_same_junction_is_not_internal():
    ways = [RoadWay(1, [1, 2, 3], [P(-100, 0), P(0, 0), P(100, 0)], PRI),
            RoadWay(2, [2, 5, 6, 2], [P(0, 0), P(-40, -80), P(40, -80), P(0, 0)], PRI)]
    links, nodes, widths = build(ways)
    c = cluster(nodes, links, 20)
    _, trimmed = shapes(c, nodes, links, widths)
    loops = [l for l in links if l.way_id == 2]
    assert loops and all(l.from_node == l.to_node == 2 for l in loops)
    extra = annotate(links, c, trimmed)
    for i, l in enumerate(links):
        if l.way_id == 2:
            assert not extra["internal"][i] and trimmed[l.link_id] is not None
