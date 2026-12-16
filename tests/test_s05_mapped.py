"""s05 mapped pedestrian graph: classify and node."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import peds  # noqa: E402

X0, Y0 = 400000.0, 2000000.0


def way(oid, pts, **tags):
    return {"osm_id": oid, "tags": tags, "coords": [(X0 + x, Y0 + y) for x, y in pts]}


@pytest.mark.parametrize("tags,want", [
    ({"highway": "footway", "footway": "sidewalk"}, ("sidewalk", True)),
    ({"highway": "footway", "footway": "crossing"}, ("crossing", True)),
    ({"highway": "footway", "crossing": "marked"}, ("crossing", True)),
    ({"highway": "steps"}, ("steps", False)),
    ({"highway": "footway", "bridge": "yes"}, ("bridge", True)),
    ({"highway": "footway", "tunnel": "yes"}, ("subway", True)),
    ({"highway": "steps", "conveying": "yes"}, ("elevator", False)),
    ({"highway": "path"}, ("path", True)),
    ({"highway": "pedestrian"}, ("footway", True)),
    ({"highway": "footway"}, ("footway", True)),
    ({"highway": "cycleway"}, None),
])
def test_classify_way(tags, want):
    assert peds.classify_way(tags) == want


def test_noding_splits_at_shared_vertex():
    g = peds.build_mapped([way(1, [(-10, 0), (0, 0), (10, 0)], highway="footway"),
                           way(2, [(0, -10), (0, 0), (0, 10)], highway="footway")])
    assert len(g.edges) == 4 and len(g.nodes) == 5


def test_noding_ignores_different_layer():
    g = peds.build_mapped([way(1, [(-10, 0), (10, 0)], highway="footway"),
                           way(2, [(0, -10), (0, 10)], highway="footway", bridge="yes", layer="1")])
    assert len(g.edges) == 2 and len(g.nodes) == 4


def test_endpoint_on_line_within_tolerance_splits():
    g = peds.build_mapped([way(1, [(-10, 0), (10, 0)], highway="footway"),
                           way(2, [(0.0, 0.2), (0, 10)], highway="footway")])
    assert len(g.edges) == 3 and len(g.nodes) == 4


def test_bridge_end_joins_ground_way():
    g = peds.build_mapped([way(1, [(-10, 0), (10, 0)], highway="footway"),
                           way(2, [(0, 0.1), (0, 20)], highway="footway", bridge="yes", layer="1")])
    assert len(g.edges) == 3 and len(g.nodes) == 4


def test_degenerate_way_skipped():
    g = peds.build_mapped([way(1, [(0, 0), (0, 0)], highway="footway"),
                           way(2, [(5, 5)], highway="footway"),
                           way(3, [(0, 0), (10, 0)], highway="cycleway")])
    assert g.edges == [] and g.nodes == {}


def test_edge_attrs():
    g = peds.build_mapped([way(7, [(0, 0), (30, 0)], highway="steps", width="2.5")], scale=1.0)
    e, = g.edges
    assert (e.kind, e.src, e.osm_id, e.width_m, e.step_free) == ("steps", "mapped", 7, 2.5, False)
    assert e.length_ground_m == pytest.approx(30.0)
