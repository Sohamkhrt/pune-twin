"""Load config/region.toml once and expose it as plain dataclasses."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "region.toml"
DATA_DIR = REPO_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
STAGE_DIR = DATA_DIR / "stage"


@dataclass(frozen=True)
class BBox:
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float

    def contains(self, lon: float, lat: float) -> bool:
        return self.min_lon <= lon <= self.max_lon and self.min_lat <= lat <= self.max_lat


@dataclass(frozen=True)
class Config:
    epsg: int
    origin_easting: float
    origin_northing: float
    region_name: str
    bbox: BBox
    chunk_size_m: int
    lod_group_sizes_m: tuple[int, ...]
    osm_url: str
    osm_fallback_url: str
    dem_url_template: str


def load(path: Path = CONFIG_PATH) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    r = raw["region"]
    return Config(
        epsg=raw["crs"]["epsg"],
        origin_easting=raw["crs"]["origin_easting"],
        origin_northing=raw["crs"]["origin_northing"],
        region_name=r["name"],
        bbox=BBox(r["min_lon"], r["min_lat"], r["max_lon"], r["max_lat"]),
        chunk_size_m=raw["chunks"]["size_m"],
        lod_group_sizes_m=tuple(raw["chunks"]["lod_group_sizes_m"]),
        osm_url=raw["sources"]["osm_url"],
        osm_fallback_url=raw["sources"]["osm_fallback_url"],
        dem_url_template=raw["sources"]["dem_url_template"],
    )
