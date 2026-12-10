"""Area config: the pilot box, clip buffer and per-area data directories."""
from __future__ import annotations

import pytest

from pune_twin.config import DATA_DIR, BBox, area_dir, load


def test_pilot_area_loaded():
    cfg = load()
    p = cfg.areas["pilot"]
    assert (p.min_lon, p.min_lat, p.max_lon, p.max_lat) == (73.765, 18.505, 73.862, 18.572)
    assert cfg.areas["region"] == cfg.bbox
    assert cfg.clip_buffer_m == 500 and cfg.junction_merge_m == 20


def test_bbox_grown_by_metres():
    b = BBox(73.80, 18.50, 73.85, 18.55).grown(500)
    assert b.min_lat == pytest.approx(18.50 - 500 / 110_600, abs=2e-5)
    assert b.max_lat == pytest.approx(18.55 + 500 / 110_600, abs=2e-5)
    assert b.min_lon < 73.80 - 0.0047 and b.max_lon > 73.85 + 0.0047


def test_bbox_grown_zero_is_identity():
    b = BBox(73.80, 18.50, 73.85, 18.55)
    assert b.grown(0) == b


def test_area_dir():
    assert area_dir("pilot") == DATA_DIR / "pilot"
    with pytest.raises(ValueError):
        area_dir("../etc")
