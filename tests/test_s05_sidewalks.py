"""s05 generated sidewalks."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import peds  # noqa: E402

X0, Y0 = 400000.0, 2000000.0
DEFAULTS = peds.load_ped_defaults()


def kerb(side, y, way_id=1, x1=100.0):
    return {"way_id": way_id, "seg": 0, "side": side, "coords": [(X0, Y0 + y), (X0 + x1, Y0 + y)]}


def ways(hw="primary", **tags):
    return {1: {"highway": hw, "tags": {"highway": hw, **tags}}}


def mapped_walk(y):
    return peds.build_mapped([{"osm_id": 9, "tags": {"highway": "footway", "footway": "sidewalk"},
                               "coords": [(X0, Y0 + y), (X0 + 100, Y0 + y)]}])


def test_generates_both_sides_for_primary():
    g = peds.Graph()
    n = peds.generate_sidewalks(g, [kerb("left", 5), kerb("right", -5)], ways(), DEFAULTS)
    assert n == 2 and {e.src for e in g.edges} == {"generated"} and {e.kind for e in g.edges} == {"sidewalk"}


def test_offset_is_outward_by_half_width():
    g = peds.Graph()
    peds.generate_sidewalks(g, [kerb("left", 5), kerb("right", -5)], ways(), DEFAULTS)
    ys = sorted(e.coords[0][1] - Y0 for e in g.edges)
    assert ys == pytest.approx([-5.75, 5.75])


def test_skips_side_with_mapped_sidewalk_within_6m():
    g = mapped_walk(6.0)
    n = peds.generate_sidewalks(g, [kerb("left", 5), kerb("right", -5)], ways(), DEFAULTS)
    assert n == 1 and g.edges[-1].coords[0][1] - Y0 < 0


def test_honours_sidewalk_no():
    ks = [kerb("left", 5), kerb("right", -5)]
    assert peds.generate_sidewalks(peds.Graph(), ks, ways(sidewalk="no"), DEFAULTS) == 0
    g = peds.Graph()
    assert peds.generate_sidewalks(g, ks, ways(**{"sidewalk:left": "no"}), DEFAULTS) == 1
    assert g.edges[0].coords[0][1] - Y0 < 0


@pytest.mark.parametrize("hw", ["motorway", "trunk", "service", "track", "primary_link"])
def test_no_sidewalk_on_unlisted_classes(hw):
    assert peds.generate_sidewalks(peds.Graph(), [kerb("left", 5)], ways(hw), DEFAULTS) == 0


def test_no_kerbs_is_empty_not_crash():
    g = peds.Graph()
    assert peds.generate_sidewalks(g, [], ways(), DEFAULTS) == 0 and g.edges == []


def test_short_kerb_skipped():
    assert peds.generate_sidewalks(peds.Graph(), [kerb("left", 5, x1=2.0)], ways(), DEFAULTS) == 0
