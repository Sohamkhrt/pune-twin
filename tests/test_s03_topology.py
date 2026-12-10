"""s03 step 1: ways split at junctions into directed links."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pyproj import Geod
from shapely.geometry import LineString, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin.crs import lonlat_to_utm  # noqa: E402
from pune_twin.roads.model import RoadWay, read_roads  # noqa: E402
from pune_twin.roads.topology import build_links, link_id  # noqa: E402

GEOD = Geod(ellps="WGS84")
X0, Y0 = lonlat_to_utm(73.84, 18.52)
BIG = box(X0 - 5000, Y0 - 5000, X0 + 5000, Y0 + 5000)
RES = {"highway": "residential"}


def P(dx: float, dy: float) -> tuple[float, float]:
    return (X0 + dx, Y0 + dy)


def way(wid, nodes, pts, tags=RES):
    return RoadWay(wid, list(nodes), [P(*p) for p in pts], dict(tags))


def fwd(links):
    return sorted((l.way_id, l.from_node, l.to_node) for l in links if l.dir == 1)


def test_t_junction_splits_through_road():
    ways = [way(10, [1, 2, 3], [(0, 0), (100, 0), (200, 0)]), way(11, [2, 4], [(100, 0), (100, 100)])]
    links, nodes = build_links(ways, BIG)
    assert fwd(links) == [(10, 1, 2), (10, 2, 3), (11, 2, 4)]
    assert nodes[2].is_junction and nodes[2].degree == 3


def test_two_way_gives_two_links_reverse_geometry():
    links, _ = build_links([way(10, [1, 2, 3], [(0, 0), (50, 10), (100, 0)])], BIG)
    assert len(links) == 2
    f = next(l for l in links if l.dir == 1)
    b = next(l for l in links if l.dir == -1)
    assert (b.from_node, b.to_node) == (f.to_node, f.from_node)
    assert b.coords == list(reversed(f.coords))
    assert b.link_id == f.link_id + 1
    assert f.link_id == link_id(10, 0, 1)


@pytest.mark.parametrize("tags,dirs", [
    ({"highway": "primary", "oneway": "yes"}, [1]),
    ({"highway": "primary", "oneway": "-1"}, [-1]),
    ({"highway": "primary", "junction": "roundabout"}, [1]),
    ({"highway": "primary", "junction": "roundabout", "oneway": "no"}, [-1, 1]),
    ({"highway": "motorway"}, [1]),
])
def test_oneway_variants(tags, dirs):
    links, _ = build_links([way(10, [1, 2], [(0, 0), (100, 0)], tags)], BIG)
    assert sorted(l.dir for l in links) == dirs


def test_oneway_reverse_link_runs_against_way_order():
    links, _ = build_links([way(10, [1, 2], [(0, 0), (100, 0)], {"highway": "primary", "oneway": "-1"})], BIG)
    assert (links[0].from_node, links[0].to_node) == (2, 1)


def test_flyover_crossing_without_shared_node_is_not_joined():
    ways = [way(10, [1, 2], [(0, 0), (200, 0)]), way(11, [3, 4], [(100, -100), (100, 100)])]
    links, nodes = build_links(ways, BIG)
    assert all(not n.is_junction for n in nodes.values())
    assert len(fwd(links)) == 2


def test_degree_two_node_between_two_ways_is_not_junction():
    ways = [way(10, [1, 2], [(0, 0), (100, 0)]), way(11, [2, 3], [(100, 0), (200, 0)])]
    _, nodes = build_links(ways, BIG)
    assert nodes[2].degree == 2 and not nodes[2].is_junction


def test_closed_ring_split_at_junctions_no_zero_length():
    ring = way(10, [1, 2, 3, 4, 1], [(0, 0), (100, 0), (100, 100), (0, 100), (0, 0)])
    spur = way(11, [3, 5], [(100, 100), (200, 200)])
    links, nodes = build_links([ring, spur], BIG)
    assert all(l.length_grid_m > 0 for l in links)
    assert nodes[3].is_junction
    assert (10, 3, 1) in fwd(links) and (10, 1, 3) in fwd(links)


def test_link_cut_at_area_edge_marks_boundary_node():
    area = box(X0 - 1000, Y0 - 1000, X0 + 1000, Y0 + 1000)
    links, nodes = build_links([way(10, [1, 2], [(0, 0), (1300, 0)])], area)
    boundary = [n for n in nodes.values() if n.is_boundary]
    assert len(boundary) == 1 and boundary[0].node_id < 0
    assert all(area.buffer(0.01).contains(LineString(l.coords)) for l in links)
    f = next(l for l in links if l.dir == 1)
    assert f.from_node == 1 and f.to_node == boundary[0].node_id
    assert f.length_grid_m == pytest.approx(1000, abs=0.01)


def test_way_leaving_and_reentering_area_gets_distinct_links_and_boundary_ids():
    area = box(X0 - 1000, Y0 - 1000, X0 + 1000, Y0 + 1000)
    w = way(10, [1, 2, 3], [(0, 0), (0, 1500), (500, 0)])  # out over the north edge and back in
    links, nodes = build_links([w], area)
    assert len({l.link_id for l in links}) == len(links) == 4
    assert len([n for n in nodes.values() if n.is_boundary]) == 2


def test_way_fully_outside_area_dropped():
    area = box(X0 - 1000, Y0 - 1000, X0 + 1000, Y0 + 1000)
    links, nodes = build_links([way(10, [1, 2], [(2000, 0), (2500, 0)])], area)
    assert links == [] and nodes == {}


def test_ground_length_close_to_geodesic():
    lon1, lat1, lon2 = 73.84, 18.52, 73.84 + 1000 / (111_320 * 0.9482)  # about 1 km east
    a, b = lonlat_to_utm(lon1, lat1), lonlat_to_utm(lon2, lat1)
    links, _ = build_links([RoadWay(10, [1, 2], [a, b], {"highway": "primary", "oneway": "yes"})], BIG)
    geodesic = GEOD.inv(lon1, lat1, lon2, lat1)[2]
    assert abs(links[0].length_ground_m - geodesic) / geodesic < 1e-3


def test_minor_flag():
    links, _ = build_links([way(10, [1, 2], [(0, 0), (100, 0)], {"highway": "service"})], BIG)
    assert all(l.is_minor for l in links)
    links, _ = build_links([way(10, [1, 2], [(0, 0), (100, 0)], {"highway": "primary"})], BIG)
    assert not any(l.is_minor for l in links)


def test_read_roads_drops_parking_aisles(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from osm_fixtures import write_pbf
    from scripts.s01_stage import run

    nodes = {1: (73.840, 18.525), 2: (73.841, 18.525), 3: (73.842, 18.525)}
    ways = [(100, [1, 2], {"highway": "service", "service": "parking_aisle"}),
            (101, [2, 3], {"highway": "service"})]
    run(write_pbf(tmp_path / "a.pbf", nodes, ways), tmp_path / "stage", buffer_m=0)
    roads = read_roads(tmp_path / "stage")
    assert [r.way_id for r in roads] == [101]
    assert roads[0].node_ids == [2, 3] and len(roads[0].coords) == 2
