"""s03 step 2: link attributes, defaults and provenance."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin.roads.attrs import assign, load_defaults, parse_lanes, parse_maxspeed, parse_width  # noqa: E402
from pune_twin.roads.model import RoadWay  # noqa: E402
from pune_twin.roads.topology import build_links  # noqa: E402
from shapely.geometry import box  # noqa: E402

DEF = load_defaults()
AREA = box(-1e7, -1e7, 1e7, 1e7)


def links_for(tags):
    w = RoadWay(10, [1, 2], [(400000.0, 2000000.0), (400100.0, 2000000.0)], tags)
    links, _ = build_links([w], AREA)
    return {l.dir: assign(l, w, DEF) for l in links}


@pytest.mark.parametrize("s,exp", [("50", 50), ("30 mph", 48.28), ("40 km/h", 40), ("IN:urban", None), ("", None)])
def test_parse_maxspeed(s, exp):
    assert (parse_maxspeed(s) == pytest.approx(exp, abs=0.01)) if exp else parse_maxspeed(s) is None


@pytest.mark.parametrize("s,exp", [("7", 7.0), ("7 m", 7.0), ("7,5", 7.5), ("wide", None)])
def test_parse_width(s, exp):
    assert parse_width(s) == exp


@pytest.mark.parametrize("s,exp", [("4", 4), ("2;3", 3), ("x", None)])
def test_parse_lanes(s, exp):
    assert parse_lanes(s) == exp


def test_lanes_forward_tag_wins():
    a = links_for({"highway": "primary", "lanes": "4", "lanes:forward": "3"})
    assert a[1]["lanes"] == 3 and a[1]["src_lanes"] == "osm"


def test_total_lanes_split_odd_to_forward():
    a = links_for({"highway": "primary", "lanes": "3"})
    assert (a[1]["lanes"], a[1]["src_lanes"]) == (2, "derived")
    assert (a[-1]["lanes"], a[-1]["src_lanes"]) == (1, "derived")


def test_two_way_single_lane():
    a = links_for({"highway": "residential", "lanes": "1"})
    assert a[1]["lanes"] == a[-1]["lanes"] == 1 and a[1]["src_lanes"] == "derived"
    assert a[1]["width_m"] == pytest.approx(DEF["residential"].lane_width_m)


def test_oneway_lanes_total_is_per_dir():
    a = links_for({"highway": "primary", "oneway": "yes", "lanes": "2"})
    assert (a[1]["lanes"], a[1]["src_lanes"]) == (2, "osm")


def test_defaults_used_and_marked():
    a = links_for({"highway": "residential"})[1]
    assert a["src_lanes"] == a["src_speed_kmh"] == a["src_width_m"] == "default"
    assert a["speed_kmh"] == DEF["residential"].speed_kmh


def test_width_tag_wins_and_warns():
    a = links_for({"highway": "primary", "oneway": "yes", "lanes": "2", "width": "12"})[1]
    assert (a["width_m"], a["src_width_m"], a["width_warning"]) == (12.0, "osm", True)
    b = links_for({"highway": "primary", "oneway": "yes", "lanes": "2"})[1]
    assert b["width_m"] == pytest.approx(7.0) and b["src_width_m"] == "derived" and not b["width_warning"]


def test_unknown_class_falls_back_to_unclassified():
    a = links_for({"highway": "bus_guideway"})[1]
    assert a["speed_kmh"] == DEF["unclassified"].speed_kmh


def test_link_road_uses_parent_lane_width():
    assert DEF["primary_link"].lane_width_m == DEF["primary"].lane_width_m
    assert DEF["primary_link"].speed_kmh == 30 and DEF["primary_link"].lanes_per_dir == 1


@pytest.mark.parametrize("tags", [
    {"highway": "residential", "oneway": "yes", "lanes": "0", "width": "5"},
    {"highway": "residential", "lanes:forward": "0", "lanes:backward": "0", "width": "5"},
])
def test_zero_lanes_falls_back_to_default(tags):
    a = links_for(tags)[1]
    assert a["lanes"] >= 1 and a["src_lanes"] == "default"


@pytest.mark.parametrize("layer", ["--1", "²", "1;2", "x"])
def test_bad_layer_tag_does_not_crash(layer):
    assert links_for({"highway": "primary", "layer": layer})[1]["layer"] in (0, 1)


def test_zero_maxspeed_falls_back_to_default():
    a = links_for({"highway": "primary", "maxspeed": "0"})[1]
    assert a["speed_kmh"] == DEF["primary"].speed_kmh and a["src_speed_kmh"] == "default"


def test_one_side_tag_gives_other_side_the_rest():
    a = links_for({"highway": "primary", "lanes": "5", "lanes:backward": "1"})
    assert (a[1]["lanes"], a[-1]["lanes"]) == (4, 1)
