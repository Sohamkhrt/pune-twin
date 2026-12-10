"""s03 step 3: turn restrictions become banned link-to-link movements."""
from __future__ import annotations

import sys
from pathlib import Path

from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin.roads.bans import build_bans  # noqa: E402
from pune_twin.roads.model import RoadWay  # noqa: E402
from pune_twin.roads.topology import build_links  # noqa: E402

X0, Y0 = 400000.0, 2000000.0
AREA = box(X0 - 1000, Y0 - 1000, X0 + 1000, Y0 + 1000)
RES = {"highway": "residential"}


def P(dx, dy):
    return (X0 + dx, Y0 + dy)


def cross():
    """4-way at node 2: W=way 10 (1-2), E=11 (2-3), N=12 (2-4), S=13 (2-5)."""
    ways = [RoadWay(10, [1, 2], [P(-100, 0), P(0, 0)], RES), RoadWay(11, [2, 3], [P(0, 0), P(100, 0)], RES),
            RoadWay(12, [2, 4], [P(0, 0), P(0, 100)], RES), RoadWay(13, [2, 5], [P(0, 0), P(0, -100)], RES)]
    links, _ = build_links(ways, AREA)
    return links


def L(links, way, fn, tn):
    return next(l.link_id for l in links if l.way_id == way and l.from_node == fn and l.to_node == tn)


def rel(rid, kind, frm, to, via_node=None, via_ways=None, incomplete=False):
    return {"relation_id": rid, "restriction": kind, "from_way": frm, "via_node": via_node,
            "via_ways": via_ways, "to_way": to, "incomplete": incomplete}


def test_no_right_turn_bans_one_pair():
    links = cross()
    bans, warn = build_bans([rel(1, "no_right_turn", 10, 13, via_node=2)], links)
    assert [(b.from_link, b.to_link) for b in bans] == [(L(links, 10, 1, 2), L(links, 13, 2, 5))]
    assert bans[0].via_node == 2 and bans[0].via_links == [] and warn == []


def test_only_straight_on_bans_all_others():
    links = cross()
    bans, _ = build_bans([rel(1, "only_straight_on", 10, 11, via_node=2)], links)
    w_in = L(links, 10, 1, 2)
    assert all(b.from_link == w_in for b in bans)
    assert sorted(b.to_link for b in bans) == sorted([L(links, 12, 2, 4), L(links, 13, 2, 5), L(links, 10, 2, 1)])


def test_via_way_sequence():
    ways = [RoadWay(10, [1, 2], [P(-100, 0), P(0, 0)], RES),
            RoadWay(20, [2, 6, 3], [P(0, 0), P(30, 5), P(60, 0)], RES),
            RoadWay(11, [3, 4], [P(60, 0), P(160, 0)], RES),
            RoadWay(12, [3, 5], [P(60, 0), P(60, 100)], RES)]
    links, _ = build_links(ways, AREA)
    bans, warn = build_bans([rel(1, "no_u_turn", 10, 11, via_ways=[20])], links)
    assert warn == []
    assert [(b.from_link, b.via_links, b.to_link) for b in bans] == \
        [(L(links, 10, 1, 2), [L(links, 20, 2, 3)], L(links, 11, 3, 4))]


def test_from_way_outside_area_goes_to_warnings():
    bans, warn = build_bans([rel(77, "no_left_turn", 999, 11, via_node=2)], cross())
    assert bans == [] and len(warn) == 1 and "77" in warn[0]


def test_from_way_not_touching_via_node_goes_to_warnings():
    bans, warn = build_bans([rel(78, "no_left_turn", 10, 11, via_node=4)], cross())
    assert bans == [] and "78" in warn[0]


def test_incomplete_relation_goes_to_warnings():
    bans, warn = build_bans([rel(79, "no_left_turn", None, 11, via_node=2, incomplete=True)], cross())
    assert bans == [] and "79" in warn[0]


def test_to_link_respects_oneway():
    ways = [RoadWay(10, [1, 2], [P(-100, 0), P(0, 0)], RES),
            RoadWay(11, [3, 2], [P(100, 0), P(0, 0)], {"highway": "residential", "oneway": "yes"})]
    links, _ = build_links(ways, AREA)
    bans, warn = build_bans([rel(5, "no_straight_on", 10, 11, via_node=2)], links)
    assert bans == [] and "5" in warn[0]   # cannot enter a one-way against its direction


def test_from_way_through_via_node_is_ambiguous_warning():
    # way 10 runs W->E straight through node 2, so two of its links end at node 2
    ways = [RoadWay(10, [1, 2, 3], [P(-100, 0), P(0, 0), P(100, 0)], RES),
            RoadWay(12, [2, 4], [P(0, 0), P(0, 100)], RES)]
    links, _ = build_links(ways, AREA)
    bans, warn = build_bans([rel(9, "no_left_turn", 10, 12, via_node=2)], links)
    assert bans == [] and "9" in warn[0] and "ambiguous" in warn[0]


def test_except_tag_kept_on_ban():
    links = cross()
    r = rel(1, "no_right_turn", 10, 13, via_node=2)
    r["tags"] = '{"type":"restriction","restriction":"no_right_turn","except":"psv;bus"}'
    bans, _ = build_bans([r], links)
    assert bans[0].exceptions == ["psv", "bus"]


def test_conditional_restriction_warned():
    links = cross()
    r = rel(2, "no_right_turn", 10, 13, via_node=2)
    r["tags"] = '{"type":"restriction","restriction":"no_right_turn","restriction:conditional":"none @ (Su)"}'
    bans, warn = build_bans([r], links)
    assert len(bans) == 1 and any("conditional" in w for w in warn)
