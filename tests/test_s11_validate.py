"""s11 validation checks."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import crs, validate as v  # noqa: E402

EPSG = 32643
E0, N0 = 400000.0, 2050000.0


def line(length):
    return np.array([[E0, N0], [E0 + length, N0]])


def test_geodesic_length_matches_scaled_grid_length():
    lon, lat = crs.utm_to_lonlat(E0, N0, EPSG)
    k = crs.scale_factor(lon, lat, EPSG)
    assert v.geodesic_length_m(line(1000.0), EPSG) == pytest.approx(1000.0 / k, rel=1e-4)


def test_check_lengths_pass_and_fail():
    lon, lat = crs.utm_to_lonlat(E0, N0, EPSG)
    k = crs.scale_factor(lon, lat, EPSG)
    good = [100.0 / k, 200.0 / k, 300.0 / k]
    pl = [line(100.0), line(200.0), line(300.0)]
    assert v.check_lengths(good, pl, EPSG, 50, 0.005, 1)["status"] == "pass"
    bad = [100.0 / k * 1.02, 200.0 / k, 300.0 / k]
    r = v.check_lengths(bad, pl, EPSG, 50, 0.005, 1)
    assert r["status"] == "fail" and r["worst"] == pytest.approx(0.02, rel=0.05)


def test_check_lengths_no_links_fails_not_crashes():
    assert v.check_lengths([], [], EPSG, 50, 0.005, 1)["status"] == "fail"
    assert v.check_lengths([2.0], [line(2.0)], EPSG, 50, 0.005, 1)["status"] == "fail"


def test_known_points():
    assert v.check_known_points([], np.zeros((0, 2)), EPSG, 2.0)["status"] == "skipped"
    lon, lat = crs.utm_to_lonlat(E0 + 1.0, N0, EPSG)
    pts = [{"name": "stn", "lon": lon, "lat": lat}]
    assert v.check_known_points(pts, np.array([[E0, N0]]), EPSG, 2.0)["status"] == "pass"
    r = v.check_known_points(pts, np.array([[E0 + 50, N0]]), EPSG, 2.0)
    assert r["status"] == "fail" and "stn" in r["detail"]
    assert v.check_known_points(pts, np.zeros((0, 2)), EPSG, 2.0)["status"] == "fail"


def test_connected_counts_islands():
    a = np.array([1, 2, 3, 10, 11, 20])
    b = np.array([2, 3, 4, 11, 12, 21])
    r = v.check_connected("g", a, b, 0.4)
    assert r["status"] == "pass" and r["islands"] == 2 and r["main_share"] == pytest.approx(4 / 9)
    assert v.check_connected("g", a, b, 0.5)["status"] == "fail"
    assert v.check_connected("g", np.array([], int), np.array([], int), 0.9)["status"] == "fail"


def test_inferred_shares_handles_empty():
    r = v.inferred_shares([], [], [], [])
    assert r["status"] == "pass" and r["signals"] == 0 and r["sidewalks"] == 0
    r = v.inferred_shares(["osm", "inferred"], ["mapped", "generated"], [100.0, 300.0], ["default", "tag", "tag", "tag"])
    assert (r["signals"], r["sidewalks"], r["lanes"]) == (0.5, 0.75, 0.25)


def test_overall():
    ok, bad, sk = {"status": "pass"}, {"status": "fail"}, {"status": "skipped"}
    assert v.overall([ok, sk]) == "pass" and v.overall([ok, bad]) == "fail" and v.overall([]) == "pass"


def test_script_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s11_validate
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s11_validate.main(["--area", "pilot"])
    assert "s05_peds" in str(e.value)


def test_report_files_and_bake_gate(tmp_path, monkeypatch):
    import json
    from scripts import s10_bake, s11_validate
    checks = [v.result("a", "pass", "ok"), v.result("b", "fail", "bad")]
    s11_validate.write_report(tmp_path / "validate", checks, v.overall(checks))
    rep = json.loads((tmp_path / "validate" / "report.json").read_text())
    assert rep["status"] == "fail" and "**fail**: b: bad" in (tmp_path / "validate" / "report.md").read_text()
    from pune_twin import config
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    for p in ["roads/links.parquet", "roads/turn_bans.parquet", "control/controls.parquet", "peds/ped_edges.parquet",
              "buildings/buildings.parquet", "terrain/ground.tif", "terrain/structures.parquet"]:
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_bytes(b"")
    with pytest.raises(SystemExit) as e:
        s10_bake.main(["--area", "pilot"])
    assert "Validation failed" in str(e.value)


def test_pilot_validation_passes():
    from pune_twin import config
    from scripts import s11_validate
    if not (config.area_dir("pilot") / "peds" / "ped_edges.parquet").exists():
        pytest.skip("needs the pilot outputs of s03, s04 and s05")
    base = config.area_dir("pilot")
    checks = s11_validate.run_checks(base, 32643, v.load_defaults())
    assert v.overall(checks) == "pass", [c for c in checks if c["status"] == "fail"]


def test_stale_report_blocks_bake_until_revalidated(tmp_path, monkeypatch):
    import json
    from pune_twin import config
    from scripts import s10_bake, s11_validate
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    for p in ["roads/links.parquet", "roads/turn_bans.parquet", "control/controls.parquet", "peds/ped_edges.parquet",
              "buildings/buildings.parquet", "terrain/ground.tif", "terrain/structures.parquet", "roads/nodes.parquet",
              "control/signals.parquet"]:
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_bytes(b"")
    s11_validate.write_report(tmp_path / "validate", [v.result("a", "pass", "ok")], "pass", v.input_stamps(tmp_path))
    assert v.stale_inputs(tmp_path, json.loads((tmp_path / "validate" / "report.json").read_text())["inputs"]) == []
    (tmp_path / "peds" / "ped_edges.parquet").write_bytes(b"changed")
    with pytest.raises(SystemExit) as e:
        s10_bake.main(["--area", "pilot"])
    assert "out of date" in str(e.value) and "ped_edges" in str(e.value)


def test_check_transit_pass_fail_skipped():
    good = [{"quality": "ok"}] * 9 + [{"quality": "poor"}]
    assert v.check_transit(good, 0.9)["status"] == "pass"
    assert v.check_transit(good, 0.95)["status"] == "fail"
    assert v.check_transit([], 0.9)["status"] == "skipped"


def test_write_rows_infers_types_and_handles_empty(tmp_path):
    import pyarrow.parquet as pq
    from shapely.geometry import Point
    from pune_twin import geoparquet
    assert geoparquet.write_rows(tmp_path / "a.parquet", [{"id": 1, "geom": Point(0, 0)}], 32643) == 1
    assert b"Point" in pq.read_metadata(tmp_path / "a.parquet").metadata[b"geo"]
    assert geoparquet.write_rows(tmp_path / "b.parquet", [], 32643) == 0
    assert b"Polygon" in pq.read_metadata(tmp_path / "b.parquet").metadata[b"geo"]
