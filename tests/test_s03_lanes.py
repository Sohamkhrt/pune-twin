"""s03 step 5: lane centrelines, kerb lines and stop lines."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from shapely.geometry import LineString, Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin.roads.lanes import kerbs, lane_centrelines, stop_line  # noqa: E402

EAST = LineString([(0, 0), (100, 0)])


def test_two_way_forward_lanes_on_left():
    lanes = lane_centrelines(EAST, 1, 3.0, oneway=False)
    assert lanes[0].coords[0][1] > 0
    west = lane_centrelines(LineString([(100, 0), (0, 0)]), 1, 3.0, oneway=False)
    assert west[0].coords[0][1] < 0


def test_lane_offsets():
    lanes = lane_centrelines(EAST, 2, 3.5, oneway=False)
    assert [round(l.coords[0][1], 3) for l in lanes] == [5.25, 1.75]   # index 0 = kerbside


def test_oneway_lanes_centred():
    lanes = lane_centrelines(EAST, 3, 3.0, oneway=True)
    assert [round(l.coords[0][1], 3) for l in lanes] == [3.0, 0.0, -3.0]


def test_lane_follows_travel_direction():
    lane = lane_centrelines(EAST, 1, 3.0, oneway=False)[0]
    assert lane.coords[0][0] < lane.coords[-1][0]


def test_kerbs_at_half_width():
    left, right = kerbs(EAST, 10.0)
    assert left.coords[0][1] == pytest.approx(5.0) and right.coords[0][1] == pytest.approx(-5.0)


def test_kerb_on_tight_curve_is_single_line():
    hairpin = LineString([(0, 0), (20, 0), (20, 2), (0, 2)])
    left, right = kerbs(hairpin, 10.0)
    assert left.geom_type == right.geom_type == "LineString"


def test_stop_line_spans_approach_lanes_only():
    poly = box(100, -20, 140, 20)
    s = stop_line(EAST, 2, 3.5, oneway=False, junction_poly=poly)
    assert s.length == pytest.approx(7.0)
    assert poly.boundary.distance(Point(s.coords[0])) < 1e-6
    assert min(y for _, y in s.coords) == pytest.approx(0.0) and max(y for _, y in s.coords) == pytest.approx(7.0)


def test_no_stop_line_without_junction():
    assert stop_line(EAST, 2, 3.5, oneway=False, junction_poly=None) is None


def test_uneven_two_way_lanes_do_not_overlap():
    # lanes=3 on a two-way road: 2 forward + 1 backward, kerbs at +-4.5 m
    fwd = [round(l.coords[0][1], 3) for l in lane_centrelines(EAST, 2, 3.0, oneway=False, total=3)]
    bwd = [round(l.coords[0][1], 3) for l in lane_centrelines(LineString([(100, 0), (0, 0)]), 1, 3.0,
                                                               oneway=False, total=3)]
    assert fwd == [3.0, 0.0] and bwd == [-3.0]
    s = stop_line(EAST, 2, 3.0, oneway=False, junction_poly=box(100, -20, 140, 20), total=3)
    ys = sorted(y for _, y in s.coords)
    assert ys == pytest.approx([-1.5, 4.5])
