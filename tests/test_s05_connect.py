"""s05 connectivity and dead ends."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import peds  # noqa: E402

X0, Y0 = 400000.0, 2000000.0


def way(oid, pts):
    return {"osm_id": oid, "tags": {"highway": "footway"}, "coords": [(X0 + x, Y0 + y) for x, y in pts]}


def test_small_component_joined_within_25m():
    g = peds.build_mapped([way(1, [(0, 0), (200, 0)]), way(2, [(100, 15), (100, 40)])])
    r = peds.connect(g)
    assert r["joined"] == 1 and len(set(r["components"].values())) == 1 and r["stranded"] == []


def test_component_beyond_25m_stranded_and_reported():
    g = peds.build_mapped([way(1, [(0, 0), (200, 0)]), way(2, [(100, 80), (100, 100)])])
    r = peds.connect(g)
    assert r["joined"] == 0 and len(r["stranded"]) == 1 and r["stranded"][0]["edges"] == 1
    assert len(set(r["components"].values())) == 2


def test_dead_end_flagged_degree_one():
    g = peds.build_mapped([way(1, [(0, 0), (50, 0), (100, 0)]), way(2, [(50, 0), (50, 30)])])
    r = peds.connect(g)
    assert len(r["dead_ends"]) == 3


def test_empty_graph_returns_empty_result():
    r = peds.connect(peds.Graph())
    assert r == {"components": {}, "dead_ends": set(), "joined": 0, "stranded": []}


def test_loop_way_no_dead_end():
    g = peds.build_mapped([way(1, [(0, 0), (30, 0), (30, 30), (0, 0)])])
    assert peds.connect(g)["dead_ends"] == set()


def test_weld_never_joins_across_layers():
    g = peds.build_mapped([way(1, [(0, 0), (200, 0)]),
                           {"osm_id": 2, "tags": {"highway": "footway", "tunnel": "yes", "layer": "-1"},
                            "coords": [(X0 + 100, Y0 + 15), (X0 + 100, Y0 + 40)]}])
    assert peds.connect(g)["joined"] == 0


def test_weld_across_a_kerb_is_a_crossing_edge():
    g = peds.build_mapped([way(1, [(0, 0), (200, 0)]), way(2, [(100, 15), (100, 40)])])
    kerb = [(X0 - 10, Y0 + 8), (X0 + 210, Y0 + 8)]
    r = peds.connect(g, barriers=[kerb])
    assert r["joined"] == 1 and r["stranded"] == []
    assert [e.kind for e in g.edges if e.src == "connector"] == ["crossing"]


def test_weld_allowed_when_kerb_not_between():
    g = peds.build_mapped([way(1, [(0, 0), (200, 0)]), way(2, [(100, 15), (100, 40)])])
    assert peds.connect(g, barriers=[[(X0 - 10, Y0 + 50), (X0 + 210, Y0 + 50)]])["joined"] == 1
    assert [e.kind for e in g.edges if e.src == "connector"] == ["footway"]


def test_edges_crossing_without_a_node_are_noded():
    g = peds.Graph()
    g.add_edge([(X0, Y0), (X0 + 100, Y0)], "footway", "generated")
    g.add_edge([(X0 + 50, Y0 - 30), (X0 + 50, Y0 + 30)], "footway", "generated")
    assert len(set(peds._components(g).values())) == 2
    r = peds.connect(g)
    assert len(set(r["components"].values())) == 1 and len(g.edges) == 4 and r["stranded"] == []


def test_crossing_on_different_layers_is_not_noded():
    g = peds.Graph()
    g.add_edge([(X0, Y0), (X0 + 100, Y0)], "footway", "generated")
    g.add_edge([(X0 + 50, Y0 - 300), (X0 + 50, Y0 + 300)], "bridge", "mapped", layer=1)
    assert len(peds.connect(g)["stranded"]) == 1


def test_points_a_rounding_step_apart_are_one_node():
    g = peds.Graph()
    assert g.node_at((X0 + 0.0004, Y0)) == g.node_at((X0 + 0.0006, Y0)) 
    assert g.node_at((X0 + 0.5, Y0)) != g.node_at((X0, Y0))
