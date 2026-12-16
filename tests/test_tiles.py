"""MVT encoding and PMTiles writing for the overview map."""
from __future__ import annotations

import gzip
import sys
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import tiles as tl  # noqa: E402


@pytest.mark.parametrize("n,want", [(0, b"\x00"), (1, b"\x01"), (127, b"\x7f"), (128, b"\x80\x01"), (300, b"\xac\x02")])
def test_varint(n, want):
    assert tl.varint(n) == want


@pytest.mark.parametrize("n,want", [(0, 0), (-1, 1), (1, 2), (-2, 3), (2, 4)])
def test_zigzag(n, want):
    assert tl.zigzag(n) == want


def test_line_commands_match_the_spec_example():
    # Mapbox Vector Tile spec 4.3.4.3: (2,2) -> (2,10) -> (10,10)
    assert tl.line_commands([np.array([[2, 2], [2, 10], [10, 10]])]) == [9, 4, 4, 18, 0, 16, 16, 0]
    assert tl.point_commands(np.array([[25, 17]])) == [9, 50, 34]


def test_tile_box_and_tiles_of():
    assert tl.tile_box(0, 0, 0) == (-tl.MERC, -tl.MERC, tl.MERC, tl.MERC)
    b = np.array([[-10.0, -10.0, 10.0, 10.0], [100.0, 100.0, 200.0, 200.0]])
    got = tl.tiles_of(b, 1)
    assert sorted(t for t in got if t[0] == 0) == [(0, 0, 0), (0, 0, 1), (0, 1, 0), (0, 1, 1)]
    assert [t for t in got if t[0] == 1] == [(1, 1, 0)]


def test_quantise_flips_y_and_drops_repeats():
    box = (0.0, 0.0, 100.0, 100.0)
    q = tl.quantise(np.array([[0.0, 100.0], [0.0, 100.0], [100.0, 0.0]]), box)
    assert q.tolist() == [[0, 0], [tl.EXTENT, tl.EXTENT]]


def test_tile_layer_clips_lines_and_filters_points():
    box = (0.0, 0.0, 100.0, 100.0)
    geoms = np.array([LineString([(-500, 50), (500, 50)]), LineString([(500, 500), (600, 600)]), Point(50, 50), Point(500, 500)],
                     dtype=object)
    props = [{"a": 1}] * 4
    out = tl.tile_layer(geoms, props, [0, 1, 2, 3], box)
    assert [o[0] for o in out] == [2, 1]                        # outside line and outside point are gone
    assert len(out[0][1]) > 0


def test_encode_tile_is_parseable_structure():
    data = tl.encode_tile({"roads": [(2, tl.line_commands([np.array([[0, 0], [10, 10]])]), {"class": "primary", "n": 3})], "empty": []})
    assert data[0] == (3 << 3 | 2) and b"roads" in data and b"primary" in data and b"empty" not in data


def test_write_pmtiles_roundtrip(tmp_path):
    from pmtiles.reader import MmapSource, Reader
    from pmtiles.tile import zxy_to_tileid  # noqa: F401
    geoms = tl.to_mercator(np.array([LineString([(350000, 2060000), (352000, 2060500)])], dtype=object), 32643)
    path = tmp_path / "o.pmtiles"
    n = tl.write_pmtiles(path, {"roads": {"geoms": geoms, "props": [{"class": "primary"}], "min_zoom": [9]}},
                         (73.7, 18.4, 73.9, 18.6), 8, 10)
    assert n >= 2                                               # zoom 9 and 10 have it, zoom 8 does not
    with open(path, "rb") as f:
        r = Reader(MmapSource(f))
        h = r.header()
        assert (h["min_zoom"], h["max_zoom"]) == (9, 10)       # the writer takes the range from the tiles
        x, y = (int(c) for c in _tile_of(geoms[0], 9))
        assert r.get(8, 0, 0) is None
        got = r.get(9, x, y)
        assert got is not None and b"primary" in gzip.decompress(got)


def _tile_of(g, z):
    cx, cy = g.centroid.x, g.centroid.y
    span = 2 * tl.MERC / 2 ** z
    return (cx + tl.MERC) // span, (tl.MERC - cy) // span


def test_pilot_overview_exists_and_reads():
    from pune_twin import config
    p = config.area_dir("pilot") / "bake" / "overview.pmtiles"
    if not p.exists():
        pytest.skip("needs data/pilot/bake/overview.pmtiles (run s10_bake)")
    from pmtiles.reader import MmapSource, Reader
    with open(p, "rb") as f:
        h = Reader(MmapSource(f)).header()
    assert 8 <= h["min_zoom"] <= h["max_zoom"] <= 14
