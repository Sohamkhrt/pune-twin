"""s09 attribute layers."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import layers as ly  # noqa: E402

D = ly.load_defaults()


def test_class_default_and_link_suffix():
    assert ly.link_values("primary", None, D)["potholes_per_km"] == 2.0
    assert ly.link_values("primary_link", None, D) == ly.link_values("primary", None, D)


def test_unknown_class_has_no_values():
    assert ly.link_values("busway", None, D) is None


def test_use_multiplier_and_clamp():
    v = ly.link_values("residential", "commercial", D)
    assert v["encroachment"] == pytest.approx(0.12 * 1.6) and v["parking"] == pytest.approx(0.35 * 1.5)
    assert all(0.0 <= v[k] <= 1.0 for k in ly.UNIT_FIELDS)
    v = ly.link_values("trunk", "it_park", D)
    assert v["lighting"] == pytest.approx(min(0.8 * 1.3, 1.0))


def test_unlisted_use_leaves_defaults():
    assert ly.link_values("tertiary", "nonsense", D) == ly.link_values("tertiary", None, D)


def test_dominant_use_ignores_other_and_unsnapped():
    got = ly.dominant_use([1, 1, 1, 2, -1], ["other", "commercial", "other", "other", "hospital"])
    assert got == {1: "commercial", 2: "other"}


def test_lamps_per_100m():
    links = [LineString([(0, 0), (200, 0)]), LineString([(0, 500), (100, 500)])]
    lamps = shapely.points([(50, 5), (150, 5)])
    assert ly.lamps_per_100m(links, lamps, 25.0) == pytest.approx([1.0, 0.0])
    assert ly.lamps_per_100m(links, np.array([], dtype=object), 25.0).tolist() == [0.0, 0.0]
    assert ly.lamps_per_100m([], lamps, 25.0).tolist() == []


@pytest.mark.parametrize("tags,want", [({"shelter": "yes"}, (0.7, "mapped")), ({"shelter": "no"}, (0.0, "mapped")),
                                       ({}, (0.2, "default"))])
def test_shelter_quality(tags, want):
    assert ly.shelter_quality(tags, D) == want


def test_build_links_lamps_raise_lighting_and_skip_unknown_class():
    from scripts import s09_layers
    ln = LineString([(0, 0), (100, 0)])
    links = [{"link_id": 1, "highway": "residential", "geom": ln}, {"link_id": 2, "highway": "busway", "geom": ln}]
    rows = s09_layers.build_links(links, {1: "commercial"}, [2.0, 0.0], D)
    assert len(rows) == 1 and rows[0]["lighting"] == pytest.approx(0.4 + 0.5)
    assert rows[0]["lighting_src"] == "mapped lamps" and rows[0]["edited"] is False and rows[0]["src"] == "inferred"


def test_build_stops_snaps_and_flags_far_stops():
    from scripts import s09_layers
    links = [{"link_id": 9, "geom": LineString([(0, 0), (100, 0)])}]
    stops = [{"osm_id": 1, "tags": {"shelter": "yes"}, "geom": shapely.Point(50, 10)},
             {"osm_id": 2, "tags": {}, "geom": shapely.Point(50, 500)}]
    rows = s09_layers.build_stops(stops, links, D)
    assert [r["link_id"] for r in rows] == [9, -1] and rows[0]["shelter_quality"] == 0.7


def test_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s09_layers
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s09_layers.main(["--area", "pilot"])
    assert "s06_buildings" in str(e.value)
