"""P1 foundation tests: coordinate maths and OSM staging on a synthetic file.

    pytest -q
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import osmium
import pyarrow.parquet as pq
import pytest
from pyproj import Geod
from shapely import wkb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

from pune_twin import crs  # noqa: E402
from pune_twin.config import load  # noqa: E402

GEOD = Geod(ellps="WGS84")
SHIVAJINAGAR = (73.8567, 18.5204)


def test_known_point_lands_in_zone_43n():
    e, n = crs.lonlat_to_utm(*SHIVAJINAGAR)
    assert 379_000 < e < 380_000
    assert 2_048_000 < n < 2_049_000
    lon, lat = crs.utm_to_lonlat(e, n)
    assert lon == pytest.approx(SHIVAJINAGAR[0], abs=1e-9)
    assert lat == pytest.approx(SHIVAJINAGAR[1], abs=1e-9)


def test_scene_round_trip_and_axes():
    cfg = load()
    e, n = crs.lonlat_to_utm(*SHIVAJINAGAR)
    x, y, z = crs.utm_to_scene(e, n, 560.0)
    assert x == pytest.approx(e - cfg.origin_easting)
    assert y == 560.0
    assert z == pytest.approx(-(n - cfg.origin_northing))
    assert crs.scene_to_utm(x, y, z) == pytest.approx((e, n, 560.0))


def test_whole_region_is_near_scene_origin():
    """Scene coordinates must stay small so float32 precision holds on the GPU."""
    b = load().bbox
    for lon, lat in [(b.min_lon, b.min_lat), (b.max_lon, b.max_lat), (b.min_lon, b.max_lat), (b.max_lon, b.min_lat)]:
        x, _, z = crs.utm_to_scene(*crs.lonlat_to_utm(lon, lat))
        assert abs(x) < 100_000 and abs(z) < 100_000
        # float32 spacing at this magnitude is under 1 cm
        assert math.ulp(abs(x)) * (2 ** 29) < 0.01  # float32 has 29 fewer mantissa bits than float64


def test_scale_factor_matches_expectation_for_pune():
    k = crs.scale_factor(*SHIVAJINAGAR)
    assert k == pytest.approx(0.99978, abs=2e-5)


def test_ground_length_matches_geodesic_within_1mm_per_km():
    """A 1 km east-west road: grid length corrected to ground must equal the geodesic."""
    lon0, lat0 = SHIVAJINAGAR
    lon1, _, _ = GEOD.fwd(lon0, lat0, 90, 1000.0)
    e0, n0 = crs.lonlat_to_utm(lon0, lat0)
    e1, n1 = crs.lonlat_to_utm(lon1, lat0)
    grid = math.hypot(e1 - e0, n1 - n0)
    ground = crs.ground_length(grid, (lon0 + lon1) / 2, lat0)
    geodesic = GEOD.inv(lon0, lat0, lon1, lat0)[2]
    assert abs(grid - geodesic) > 0.1          # the raw grid length is ~22 cm short
    assert ground == pytest.approx(geodesic, abs=0.001)


def test_chunk_keys_are_grid_aligned():
    assert crs.chunk_key(379_320.8, 2_048_144.6) == (758, 4096)
    assert crs.chunk_origin(758, 4096) == (379_000, 2_048_000)
    assert crs.chunk_key(379_500.0, 2_048_500.0) == (759, 4097)


@pytest.fixture()
def synthetic_pbf(tmp_path: Path) -> Path:
    """A tiny Pune-like OSM file: a primary road, a footway, a building, a signal,
    a speed breaker, and one road far outside the region that must be dropped."""
    path = tmp_path / "t.osm.pbf"
    w = osmium.SimpleWriter(str(path))
    pts = {1: (73.8500, 18.5200), 2: (73.8510, 18.5200), 3: (73.8510, 18.5210), 4: (73.8500, 18.5210),
           5: (73.8505, 18.5195), 6: (73.8505, 18.5215), 7: (72.80, 19.07), 8: (72.81, 19.07)}
    for i, ll in pts.items():
        w.add_node(osmium.osm.mutable.Node(id=i, location=ll, tags={}))
    w.add_node(osmium.osm.mutable.Node(id=10, location=(73.8505, 18.5200), tags={"highway": "traffic_signals"}))
    w.add_node(osmium.osm.mutable.Node(id=11, location=(73.8502, 18.5200), tags={"traffic_calming": "bump"}))
    w.add_way(osmium.osm.mutable.Way(id=100, nodes=[1, 2], tags={"highway": "primary", "lanes": "4", "name": "Test Road"}))
    w.add_way(osmium.osm.mutable.Way(id=101, nodes=[5, 6], tags={"highway": "footway", "footway": "crossing"}))
    w.add_way(osmium.osm.mutable.Way(id=102, nodes=[1, 2, 3, 4, 1], tags={"building": "apartments", "building:levels": "7"}))
    w.add_way(osmium.osm.mutable.Way(id=103, nodes=[7, 8], tags={"highway": "trunk", "name": "Mumbai road"}))
    w.close()
    return path


def test_stage_clips_and_reprojects(synthetic_pbf: Path, tmp_path: Path):
    from scripts.s01_stage import run

    out = tmp_path / "stage"
    counts = run(synthetic_pbf, out)
    assert counts["roads"] == 1, "the Mumbai road outside the region must be dropped"
    assert counts["peds"] == 1
    assert counts["buildings"] == 1
    assert counts["control"] == 2

    roads = pq.read_table(out / "roads.parquet").to_pylist()
    line = wkb.loads(roads[0]["geometry"])
    tags = json.loads(roads[0]["tags"])
    assert tags["lanes"] == "4"
    # ~106 m east-west road at 18.52 N; grid length is UTM metres
    geodesic = GEOD.inv(73.85, 18.52, 73.851, 18.52)[2]
    assert line.length == pytest.approx(geodesic * crs.scale_factor(73.8505, 18.52), rel=1e-6)

    meta = json.loads(pq.read_schema(out / "roads.parquet").metadata[b"geo"])
    assert meta["columns"]["geometry"]["crs"]["id"]["code"] == 32643

    bld = wkb.loads(pq.read_table(out / "buildings.parquet").to_pylist()[0]["geometry"])
    assert bld.area == pytest.approx(106 * 111, rel=0.05)
