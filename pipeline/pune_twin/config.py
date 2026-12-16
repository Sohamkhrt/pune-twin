"""Load config/region.toml once and expose it as plain dataclasses."""
from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "region.toml"
DATA_DIR = REPO_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
STAGE_DIR = DATA_DIR / "stage"
AREAS = ("region", "pilot")
M_PER_DEG_LAT = 110_600.0


@dataclass(frozen=True)
class BBox:
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float

    def contains(self, lon: float, lat: float) -> bool:
        return self.min_lon <= lon <= self.max_lon and self.min_lat <= lat <= self.max_lat

    def grown(self, metres: float) -> "BBox":
        """Grow the box outward by `metres` on every side (approximate, always outward)."""
        if metres == 0:
            return self
        dlat = metres / M_PER_DEG_LAT
        # widest longitude step happens at the latitude furthest from the equator
        lat = max(abs(self.min_lat), abs(self.max_lat)) + dlat
        dlon = metres / (M_PER_DEG_LAT * math.cos(math.radians(lat)))
        return BBox(self.min_lon - dlon, self.min_lat - dlat, self.max_lon + dlon, self.max_lat + dlat)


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
    areas: dict[str, BBox]
    clip_buffer_m: float
    junction_merge_m: float


def load_toml(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def area_dir(area: str) -> Path:
    """Data directory of one area: data/region or data/pilot."""
    if area not in AREAS:
        raise ValueError(f"unknown area {area!r}; expected one of {AREAS}")
    return DATA_DIR / area


def load(path: Path = CONFIG_PATH) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    r = raw["region"]
    p = raw["pilot"]
    region = BBox(r["min_lon"], r["min_lat"], r["max_lon"], r["max_lat"])
    return Config(
        epsg=raw["crs"]["epsg"],
        origin_easting=raw["crs"]["origin_easting"],
        origin_northing=raw["crs"]["origin_northing"],
        region_name=r["name"],
        bbox=region,
        chunk_size_m=raw["chunks"]["size_m"],
        lod_group_sizes_m=tuple(raw["chunks"]["lod_group_sizes_m"]),
        osm_url=raw["sources"]["osm_url"],
        osm_fallback_url=raw["sources"]["osm_fallback_url"],
        dem_url_template=raw["sources"]["dem_url_template"],
        areas={"region": region, "pilot": BBox(p["min_lon"], p["min_lat"], p["max_lon"], p["max_lat"])},
        clip_buffer_m=float(raw["roads"]["clip_buffer_m"]),
        junction_merge_m=float(raw["roads"]["junction_merge_m"]),
    )
