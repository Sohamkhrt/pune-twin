"""s01_stage additions for s03_roads: node ids, turn restrictions, buffered clip, --area."""
from __future__ import annotations

import sys
from pathlib import Path

import pyarrow.parquet as pq
from shapely import wkb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from osm_fixtures import write_pbf  # noqa: E402
from pune_twin import config  # noqa: E402
from pune_twin.config import BBox  # noqa: E402
from scripts import s01_stage  # noqa: E402
from scripts.s01_stage import run  # noqa: E402

PILOT = config.load().areas["pilot"]
SMALL_BOX = BBox(73.840, 18.520, 73.850, 18.530)
DEG_PER_M = 1 / 110_600  # latitude degrees per metre
PRIMARY = {"highway": "primary"}


def test_roads_keep_node_ids(tmp_path):
    pbf = write_pbf(tmp_path / "a.pbf", {1: (73.840, 18.530), 2: (73.841, 18.530)}, [(100, [1, 2], PRIMARY)])
    run(pbf, tmp_path / "out", bbox=PILOT)
    row = pq.read_table(tmp_path / "out" / "roads.parquet").to_pylist()[0]
    assert row["node_ids"] == [1, 2]
    assert len(wkb.loads(row["geometry"]).coords) == 2


def test_way_crossing_box_with_no_sampled_node_inside_is_kept(tmp_path):
    # nodes 0, 2 (middle) and 4 lie outside SMALL_BOX; only node 1 is inside
    nodes = {1: (73.830, 18.525), 2: (73.845, 18.525), 3: (73.860, 18.525), 4: (73.870, 18.525), 5: (73.880, 18.525)}
    pbf = write_pbf(tmp_path / "a.pbf", nodes, [(100, [1, 2, 3, 4, 5], PRIMARY)])
    counts = run(pbf, tmp_path / "out", bbox=SMALL_BOX, buffer_m=0)
    assert counts["roads"] == 1


def test_way_outside_buffer_dropped_inside_buffer_kept(tmp_path):
    near, far = 18.530 + 300 * DEG_PER_M, 18.530 + 800 * DEG_PER_M
    nodes = {1: (73.842, near), 2: (73.844, near), 3: (73.842, far), 4: (73.844, far)}
    pbf = write_pbf(tmp_path / "a.pbf", nodes, [(100, [1, 2], PRIMARY), (101, [3, 4], PRIMARY)])
    assert run(pbf, tmp_path / "out", bbox=SMALL_BOX, buffer_m=500)["roads"] == 1


def test_restrictions_staged(tmp_path):
    nodes = {1: (73.841, 18.525), 2: (73.842, 18.525), 3: (73.843, 18.525), 4: (73.842, 18.526), 5: (73.843, 18.526)}
    ways = [(100, [1, 2], PRIMARY), (101, [2, 4], PRIMARY), (102, [2, 3], PRIMARY), (103, [3, 5], PRIMARY)]
    rels = [
        (900, [("w", 100, "from"), ("n", 2, "via"), ("w", 101, "to")],
         {"type": "restriction", "restriction": "no_right_turn"}),
        (901, [("w", 100, "from"), ("w", 102, "via"), ("w", 103, "to")],
         {"type": "restriction", "restriction": "only_straight_on"}),
        (902, [("n", 2, "via"), ("w", 101, "to")],
         {"type": "restriction", "restriction": "no_left_turn"}),
    ]
    pbf = write_pbf(tmp_path / "a.pbf", nodes, ways, rels)
    counts = run(pbf, tmp_path / "out", bbox=SMALL_BOX)
    assert counts["restrictions"] == 3
    rows = {r["relation_id"]: r for r in pq.read_table(tmp_path / "out" / "restrictions.parquet").to_pylist()}
    assert rows[900]["restriction"] == "no_right_turn" and rows[900]["via_node"] == 2
    assert rows[900]["from_way"] == 100 and rows[900]["to_way"] == 101
    assert rows[900]["incomplete"] is False
    assert rows[901]["via_ways"] == [102] and rows[901]["via_node"] is None
    assert rows[902]["incomplete"] is True


def test_cli_area_pilot_writes_to_pilot_dir(monkeypatch, tmp_path):
    pbf = write_pbf(tmp_path / "a.pbf", {1: (73.840, 18.530), 2: (73.841, 18.530)}, [(100, [1, 2], PRIMARY)])
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    s01_stage.main(["--area", "pilot", "--pbf", str(pbf)])
    assert (tmp_path / "pilot" / "stage" / "roads.parquet").exists()


def test_restriction_with_several_from_ways_is_incomplete():
    from types import SimpleNamespace as M
    from scripts.s01_stage import restriction_row
    members = [M(role="from", type="w", ref=1), M(role="from", type="w", ref=2),
               M(role="via", type="n", ref=9), M(role="to", type="w", ref=3)]
    assert restriction_row(5, {"restriction": "no_entry"}, members)["incomplete"]
    assert not restriction_row(6, {"restriction": "no_left_turn"}, members[1:])["incomplete"]
