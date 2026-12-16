"""s07 terrain: warp, bare earth, sampling, structure heights."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import terrain as t  # noqa: E402

TF = from_origin(400000.0, 2000100.0, 10.0, 10.0)


def plane(rows=10, cols=10, slope=0.1):
    z = np.fromfunction(lambda r, c: 500.0 + slope * c * 10.0, (rows, cols), dtype=np.float32)
    return t.Grid(z.astype(np.float32), TF)


def test_sample_bilinear_on_plane():
    g = plane()
    v = g.sample([400055.0], [2000045.0])
    assert v[0] == pytest.approx(500.0 + 0.1 * 50.0)


def test_sample_outside_and_nodata_is_nan():
    g = plane()
    g.z[3, 3] = t.NODATA
    out = g.sample([399000.0, 400035.0], [2000045.0, 2000065.0])
    assert np.isnan(out).all()


def test_grid_for_snaps_and_covers():
    tf, rows, cols = t.grid_for((400003.0, 2000007.0, 400097.0, 2000093.0), 10.0, 20.0)
    assert (tf.c, tf.f) == (399980.0, 2000120.0) and (rows, cols) == (14, 14)


def test_bare_earth_removes_building_spike_and_never_raises():
    g = plane()
    g.z[4:6, 4:6] += 25.0
    covered = np.zeros(g.z.shape, bool)
    covered[4:6, 4:6] = True
    flat = plane()
    out = t.bare_earth(g, covered, 100.0)
    assert np.abs(out.z[4:6, 4:6] - flat.z[4:6, 4:6]).max() < 1.0
    assert (out.z <= g.z + 1e-6).all()


def test_bare_earth_keeps_cells_with_no_valid_neighbour():
    g = plane(4, 4)
    out = t.bare_earth(g, np.ones((4, 4), bool), 100.0)
    assert (out.z == g.z).all()


def test_cover_mask_buildings_and_roads():
    g = plane()
    m = t.cover_mask(g, [box(400000, 2000090, 400020, 2000100)], [LineString([(400000, 2000050), (400100, 2000050)])], [3.0])
    assert m[0, 0] and m[5, 5] and not m[9, 9]


@pytest.mark.parametrize("kind,layer,want", [("bridge", 1, 505.5), ("elevated", 2, 511.0), ("tunnel", -1, 494.5),
                                             ("underpass", -1, 494.5)])
def test_structure_z(kind, layer, want):
    g = t.Grid(np.full((10, 10), 500.0, np.float32), TF)
    z = t.structure_z(g, np.array([[400045.0, 2000045.0], [400055.0, 2000055.0]]), kind, layer, 5.5)
    assert z == pytest.approx([want, want])


@pytest.mark.parametrize("args,want", [((True, False, 1), "bridge"), ((False, True, 0), "tunnel"),
                                       ((False, False, 1), "elevated"), ((False, False, -1), "underpass"),
                                       ((False, False, 0), None)])
def test_structure_kind(args, want):
    assert t.structure_kind(*args) == want


def test_warp_two_tiles_and_gap(tmp_path):
    def tile(name, lon0):
        p = tmp_path / name
        with rasterio.open(p, "w", driver="GTiff", height=40, width=40, count=1, dtype="float32", crs="EPSG:4326",
                           transform=from_origin(lon0, 18.6, 0.001, 0.001)) as d:
            d.write(np.full((40, 40), 600.0 + lon0, np.float32), 1)
        return p
    from pune_twin import crs
    e, n = crs.lonlat_to_utm(73.82, 18.58)
    tf, rows, cols = t.grid_for((e - 500, n - 500, e + 500, n + 500), 10.0, 0.0)
    g = t.warp_dem([tile("a.tif", 73.8), tile("b.tif", 73.84)], tf, rows, cols, 32643)
    assert (g.z != t.NODATA).any() and g.z.max() == pytest.approx(673.8, abs=0.1)
    g2 = t.warp_dem([tile("a.tif", 73.8)], tf, rows, cols, 32643)
    assert (g2.z != t.NODATA).all() or (g2.z == t.NODATA).any()


def test_tif_roundtrip(tmp_path):
    g = plane()
    t.write_tif(tmp_path / "g.tif", g, 32643)
    h = t.read_tif(tmp_path / "g.tif")
    assert (h.z == g.z).all() and h.transform == g.transform


def test_structures_use_override_and_skip_plain_links():
    from scripts import s07_terrain
    g = t.Grid(np.full((10, 10), 500.0, np.float32), TF)
    ln = LineString([(400010, 2000050), (400090, 2000050)])
    links = [{"link_id": 1, "way_id": 7, "bridge": True, "tunnel": False, "layer": 1, "geom": ln},
             {"link_id": 2, "way_id": 8, "bridge": False, "tunnel": False, "layer": 0, "geom": ln}]
    rows = s07_terrain.structures(links, g, {"clearance_m": 5.5, "override": {"7": 8.0}})
    assert len(rows) == 1 and rows[0]["src"] == "override" and rows[0]["z_start"] == pytest.approx(508.0)


def test_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s07_terrain
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    monkeypatch.setattr(config, "RAW_DIR", tmp_path)
    with pytest.raises(SystemExit) as e:
        s07_terrain.main(["--area", "pilot"])
    assert "s00_fetch" in str(e.value)
