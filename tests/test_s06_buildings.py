"""s06 buildings: height, classification, snapping."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import buildings as b  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

D = b.load_defaults()


@pytest.mark.parametrize("tags,area,want", [
    ({"height": "21.5"}, 100, (21.5, "tag")),
    ({"height": "12 m", "building:levels": "3"}, 100, (12.0, "tag")),
    ({"building:levels": "4"}, 100, (4 * 3.2 + 1.5, "levels")),
    ({"building:levels": "4", "roof:levels": "1"}, 100, (5 * 3.2 + 1.5, "levels")),
    ({"building": "apartments"}, 300, (18.0, "default")),
    ({"building": "yes"}, 10, (3.0, "default")),
    ({"building": "commercial"}, 2000, (16.0, "default")),
    ({"building": "weird"}, 100, (8.0, "default")),
    ({"height": "abc", "building:levels": "x"}, 100, (8.0, "default")),
    ({"height": "-3"}, 100, (8.0, "default")),
])
def test_height(tags, area, want):
    h, src, _ = b.height(tags, area, D)
    assert h == pytest.approx(want[0]) and src == want[1]


@pytest.mark.parametrize("tags,area,lu,want", [
    ({"amenity": "hospital"}, 100, None, ("hospital", "tag")),
    ({"building": "school"}, 100, None, ("education", "tag")),
    ({"office": "government"}, 100, None, ("government", "tag")),
    ({"office": "company", "name": "Acme Software Park"}, 100, None, ("it_park", "tag")),
    ({"building": "apartments"}, 500, "residential", ("residential_society", "tag")),
    ({"building": "yes"}, 40, "residential", ("dense_settlement", "landuse")),
    ({"building": "yes"}, 300, "residential", ("residential", "landuse")),
    ({"building": "yes"}, 300, "cantonment", ("cantonment", "landuse")),
    ({"building": "yes"}, 300, None, ("other", "default")),
    ({"building": "house"}, 300, "industrial", ("residential", "tag")),
])
def test_classify(tags, area, lu, want):
    assert b.classify(tags, area, lu) == want


def test_landuse_smallest_polygon_wins_and_misses_are_none():
    polys = [box(0, 0, 100, 100), box(10, 10, 30, 30)]
    pts = shapely.points([(20, 20), (60, 60), (500, 500)])
    assert b.landuse_for(pts, polys, ["residential", "education"]) == ["education", "residential", None]


def test_landuse_empty_inputs():
    assert b.landuse_for(shapely.points([(1, 1)]), [], []) == [None]


def test_snap_nearest_within_and_beyond():
    pts = shapely.points([(0, 0), (1000, 1000)])
    idx, dist = b.snap_nearest(pts, [Point(3, 4), Point(50, 50)], 10.0)
    assert list(idx) == [0, -1] and dist[0] == pytest.approx(5.0) and np.isinf(dist[1])


def test_snap_nothing_to_snap_to():
    idx, dist = b.snap_nearest(shapely.points([(0, 0)]), [], 10.0)
    assert list(idx) == [-1] and np.isinf(dist[0])


def test_landuse_many_points_one_polygon():
    pts = shapely.points([(1, 1), (2, 2), (900, 900), (3, 3)])
    assert b.landuse_for(pts, [box(0, 0, 10, 10)], ["education"]) == ["education", "education", None, "education"]


def test_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s06_buildings
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s06_buildings.main(["--area", "pilot"])
    assert "s05_peds" in str(e.value)


def test_coverage_counts_cells():
    from scripts import s06_buildings
    row = {"geom": box(10, 10, 20, 20), "height_src": "default", "use_class": "other", "walk_node": -1,
           "drive_link_id": 5}
    cells = s06_buildings.coverage([row, {**row, "height_src": "tag", "use_class": "residential", "walk_node": 3}])
    assert len(cells) == 1 and cells[0]["buildings"] == 2 and cells[0]["share_guessed_height"] == 0.5
    assert cells[0]["share_no_walk"] == 0.5 and cells[0]["share_no_drive"] == 0.0
    assert s06_buildings.coverage([]) == []
