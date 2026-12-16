"""s08 transit: feed reading and checks, stop snapping, map matching."""
from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import transit as tt  # noqa: E402

D = tt.load_defaults()


def feed(**over):
    t = {"agency.txt": [{"agency_id": "A"}],
         "stops.txt": [{"stop_id": "1", "stop_lat": "18.5", "stop_lon": "73.8"},
                       {"stop_id": "2", "stop_lat": "18.51", "stop_lon": "73.81"}],
         "routes.txt": [{"route_id": "R"}],
         "trips.txt": [{"trip_id": "T", "route_id": "R", "shape_id": "S"}],
         "shapes.txt": [{"shape_id": "S"}],
         "stop_times.txt": [{"trip_id": "T", "stop_id": "1", "arrival_time": "06:00:00"},
                            {"trip_id": "T", "stop_id": "2", "arrival_time": "06:05:00"}]}
    t.update(over)
    return t


def failed(checks):
    return {c["name"] for c in checks if c["status"] == "fail"}


def test_clean_feed_passes():
    assert failed(tt.check_feed(feed(), D)) == set()


@pytest.mark.parametrize("over,name", [
    ({"trips.txt": [{"trip_id": "T", "route_id": "X", "shape_id": "S"}]}, "trips reference routes"),
    ({"trips.txt": [{"trip_id": "T", "route_id": "R", "shape_id": "Z"}]}, "trips reference shapes"),
    ({"stop_times.txt": [{"trip_id": "T", "stop_id": "9", "arrival_time": "06:00:00"}]}, "stop_times reference trips and stops"),
    ({"stop_times.txt": [{"trip_id": "T", "stop_id": "1", "arrival_time": "06:10:00"},
                         {"trip_id": "T", "stop_id": "2", "arrival_time": "06:05:00"}]}, "times run forward"),
    ({"stop_times.txt": [{"trip_id": "T", "stop_id": "1", "arrival_time": "6:10"}]}, "times run forward"),
    ({"stops.txt": [{"stop_id": "1", "stop_lat": "28.5", "stop_lon": "73.8"}]}, "stops near Pune"),
    ({"stops.txt": [{"stop_id": "1", "stop_lat": "18.5", "stop_lon": "73.8"}] * 2}, "unique ids"),
])
def test_feed_problems_are_named(over, name):
    assert name in failed(tt.check_feed(feed(**over), D))


@pytest.mark.parametrize("s,want", [("06:10:00", 22200), ("25:30:00", 91800), ("", None), ("6:10", None), ("06:61:00", None)])
def test_parse_time(s, want):
    assert tt.parse_time(s) == want


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for n, c in files.items():
            z.writestr(n, c)


def test_read_gtfs_and_rejections(tmp_path):
    base = {n: "x\n1\n" for n in tt.REQUIRED}
    make_zip(tmp_path / "ok.zip", {**base, "evil/../x.txt": "a", "stops.txt": "stop_id,stop_name\n1,A\n"})
    t = tt.read_gtfs(tmp_path / "ok.zip", 10 ** 6)
    assert t["stops.txt"] == [{"stop_id": "1", "stop_name": "A"}] and "evil/../x.txt" not in t
    make_zip(tmp_path / "short.zip", {"stops.txt": "a\n1\n"})
    with pytest.raises(ValueError, match="lacks"):
        tt.read_gtfs(tmp_path / "short.zip", 10 ** 6)
    with pytest.raises(ValueError, match="larger"):
        tt.read_gtfs(tmp_path / "ok.zip", 10)


def test_stop_snap_within_and_beyond():
    links = [LineString([(0, 0), (100, 0)]), LineString([(0, 500), (100, 500)])]
    pts = shapely.points([(30, 5), (50, 200), (60, 495)])
    idx, dist, off = tt.stop_snap(pts, links, 60.0)
    assert idx.tolist() == [0, -1, 1] and dist[0] == pytest.approx(5.0) and off[0] == pytest.approx(30.0)
    assert np.isinf(dist[1]) and np.isnan(off[1])
    assert tt.stop_snap(shapely.points(np.empty((0, 2))), links, 60.0)[0].tolist() == []


def test_thin_keeps_ends_and_spacing():
    xy = np.array([[0.0, 0], [5, 0], [30, 0], [35, 0], [70, 0], [72, 0]])
    assert tt.thin(xy, 25.0).tolist() == [[0, 0], [30, 0], [70, 0], [72, 0]]
    assert tt.thin(xy[:2], 25.0).tolist() == xy[:2].tolist()


def grid_net():
    """Three east-west links in a row (0->1->2->3) and a north detour 1 -> 4 -> 2 that is longer."""
    geoms = [LineString([(0, 0), (100, 0)]), LineString([(100, 0), (200, 0)]), LineString([(200, 0), (300, 0)]),
             LineString([(100, 0), (150, 150)]), LineString([(150, 150), (200, 0)])]
    fr = np.array([0, 1, 2, 1, 4]); to = np.array([1, 2, 3, 4, 2])
    ln = np.array([g.length for g in geoms])
    return np.array(geoms, dtype=object), tt.Network(fr, to, ln)


def test_network_path_and_reach_limit():
    g, net = grid_net()
    assert net.path(0, 2, 600.0) == [1] and net.path(0, 1, 600.0) == [] and net.path(0, 0, 600.0) == []
    assert net.path(2, 0, 600.0) is None                      # one-way
    assert net.path(0, 2, 50.0) is None                       # beyond the search limit


def test_map_match_follows_the_road_and_fills_the_gap():
    g, net = grid_net()
    xy = np.array([[10.0, 3], [90, -2], [250, 4], [290, 1]])  # skips link 1 between samples
    links, share = tt.map_match(xy, g, shapely.STRtree(g), net, D)
    assert links == [0, 1, 2] and share == 1.0


def test_map_match_no_candidates_and_break():
    g, net = grid_net()
    tree = shapely.STRtree(g)
    assert tt.map_match(np.array([[5000.0, 5000], [5100, 5000]]), g, tree, net, D) == ([], 0.0)
    links, share = tt.map_match(np.array([[10.0, 0], [5000, 5000], [250, 0]]), g, tree, net, D)
    assert links == [0, 1, 2] and share == pytest.approx(2 / 3)          # the run after the break is joined by link 1


def test_map_match_unreachable_restarts():
    g, net = grid_net()
    links, share = tt.map_match(np.array([[250.0, 0], [50, 0]]), g, shapely.STRtree(g), net, D)   # against the one-way
    assert links == [2, 0] and share == pytest.approx(0.5)               # the jump 2 -> 0 counts against the match


def test_metro_line_names_and_status():
    assert tt.metro_line({"railway": "subway", "name": "Pune Metro Line 1: Purple Line"}) == "Purple"
    assert tt.metro_line({"railway": "subway", "name": "Pune Metro Line 3 (Pink Line)"}) == "Line 3"
    assert tt.metro_line({"railway": "subway", "name": "Pune Metro Aqua Line"}) == "Aqua"
    assert tt.metro_line({"railway": "subway", "name": "Pune Metro"}) == "unknown"
    assert tt.metro_line({"railway": "rail", "name": "Pune Metro Line 1"}) is None
    assert tt.metro_line({"railway": "subway", "name": "Delhi tunnel"}) is None
    assert tt.metro_status({"railway": "construction"}) == "construction"
    assert tt.metro_status({"railway": "subway", "proposed": "subway"}) == "proposed"
    assert tt.metro_status({"railway": "subway"}) == "operational"


def test_script_errors_name_the_fix(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s08_transit
    monkeypatch.setattr(config, "RAW_DIR", tmp_path)
    with pytest.raises(SystemExit) as e:
        s08_transit.main(["--area", "pilot"])
    assert "croyla/pmpml-gtfs" in str(e.value)
    (tmp_path / "gtfs").mkdir()
    make_zip(tmp_path / "gtfs" / s08_transit.FEED, {"stops.txt": "a\n1\n"})
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s08_transit.main(["--area", "pilot"])
    assert "s03_roads" in str(e.value)


def test_bad_feed_exits_cleanly(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s08_transit
    monkeypatch.setattr(config, "RAW_DIR", tmp_path)
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    (tmp_path / "gtfs").mkdir()
    (tmp_path / "gtfs" / s08_transit.FEED).write_bytes(b"not a zip")
    for p in ("roads/links.parquet", "stage/rail.parquet"):
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_bytes(b"")
    with pytest.raises(SystemExit) as e:
        s08_transit.main(["--area", "pilot"])
    assert "Cannot read" in str(e.value)


def test_pilot_outputs_are_consistent():
    from pune_twin import config
    import pyarrow.parquet as pq
    out = config.area_dir("pilot") / "transit"
    if not (out / "patterns.parquet").exists():
        pytest.skip("needs data/pilot/transit (run s08_transit --area pilot)")
    pat = pq.read_table(out / "patterns.parquet", columns=["shape_id", "matched_share"]).to_pylist()
    assert pat and all(0.0 <= p["matched_share"] <= 1.0 for p in pat)
    links = {r["shape_id"] for r in pq.read_table(out / "shape_links.parquet", columns=["shape_id"]).to_pylist()}
    assert links <= {p["shape_id"] for p in pat}
    trips = {r["trip_id"] for r in pq.read_table(out / "trips.parquet", columns=["trip_id"]).to_pylist()}
    st = pq.read_table(out / "stop_times.parquet", columns=["trip_id"]).column(0).to_pylist()
    assert set(st) <= trips


def test_blank_times_and_unsorted_rows_are_fine_but_backwards_is_not():
    ok = feed(**{"stop_times.txt": [{"trip_id": "T", "stop_id": "2", "stop_sequence": "2", "arrival_time": "06:05:00"},
                                    {"trip_id": "T", "stop_id": "1", "stop_sequence": "1", "arrival_time": "06:00:00"},
                                    {"trip_id": "T", "stop_id": "1", "stop_sequence": "3", "arrival_time": ""}]})
    assert failed(tt.check_feed(ok, D)) == set()
    bad = feed(**{"stop_times.txt": [{"trip_id": "T", "stop_id": "1", "stop_sequence": "1", "arrival_time": "06:10:00"},
                                     {"trip_id": "T", "stop_id": "2", "stop_sequence": "2", "arrival_time": "06:05:00"}]})
    assert "times run forward" in failed(tt.check_feed(bad, D))


def test_blank_coordinates_and_short_rows_do_not_crash():
    t = feed(**{"stops.txt": [{"stop_id": "1", "stop_lat": "", "stop_lon": ""}, {"stop_id": "2", "stop_lat": "18.5", "stop_lon": "73.8"}]})
    assert "stops near Pune" not in failed(tt.check_feed(t, D))
    assert tt.parse_time(None) is None and tt.coord({"stop_lat": "x", "stop_lon": "1"}) is None


def test_zip_that_lies_about_its_size_is_stopped(tmp_path):
    base = {n: "a\n1\n" for n in tt.REQUIRED}
    base["stops.txt"] = "a\n" + "1\n" * 5000
    make_zip(tmp_path / "f.zip", base)
    with pytest.raises(ValueError, match="larger"):
        tt.read_gtfs(tmp_path / "f.zip", 2000)


def test_midnight_time_is_zero_not_missing():
    from scripts import s08_transit
    assert s08_transit._secs("00:00:00") == 0 and s08_transit._secs("") == -1 and s08_transit._secs(None) == -1


def test_runs_split_a_shape_that_leaves_the_area():
    from scripts import s08_transit
    runs = s08_transit._runs(np.array([True, True, False, False, True, True, True]))
    assert [(r.start, r.stop) for r in runs] == [(0, 2), (4, 7)]
    assert s08_transit._runs(np.array([False, False])) == [] and s08_transit._layer("-1;-2") == 0 and s08_transit._layer("2") == 2


def test_no_driving_backwards_on_a_directed_link():
    g, net = grid_net()
    xy = np.array([[80.0, 2], [20, 2]])                       # second point is behind the first on link 0
    links, share = tt.map_match(xy, g, shapely.STRtree(g), net, D)
    assert share < 1.0 or links == [0]


def test_gap_in_chain_lowers_the_share():
    g = np.array([LineString([(0, 0), (100, 0)]), LineString([(5000, 0), (5100, 0)])], dtype=object)
    net = tt.Network(np.array([0, 2]), np.array([1, 3]), np.array([100.0, 100.0]))
    d = {**D, "candidate_radius_m": 40.0}
    links, share = tt.map_match(np.array([[50.0, 0], [5050.0, 0]]), g, shapely.STRtree(g), net, d)
    assert share <= 0.5


@pytest.mark.parametrize("name,want", [("Metro Line 12 extension", "unknown"), ("Pune Metro Line 1: Purple Line", "Purple"),
                                       ("Pune Metro Line 3 (Pink Line)", "Line 3"), ("Maplestory", None)])
def test_metro_names_use_word_boundaries(name, want):
    assert tt.metro_line({"railway": "subway", "name": name}) == want
