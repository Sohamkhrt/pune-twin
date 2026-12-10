"""The one place where coordinates are transformed.

Three coordinate spaces exist in the project:

* WGS84 lon/lat (EPSG:4326): only in raw inputs (OSM, GTFS).
* UTM grid metres (EPSG:32643): everything stored from stage 02 onward.
* Scene metres: UTM minus the project origin. X = easting, Y = up,
  Z = -northing (Three.js is right-handed, Y-up).

UTM grid distances are not ground distances. Pune sits ~120 km west of
the zone 43 central meridian (75 E), where the point scale factor is
about 0.99978, so grid lengths run ~0.022 % short (22 cm per km).
Geometry keeps grid metres; the simulation converts link lengths to
ground metres with `ground_length()` so speeds and times are true.
"""
from __future__ import annotations

import math
from functools import lru_cache

from pyproj import CRS, Proj, Transformer

from .config import Config, load

WGS84 = 4326


@lru_cache(maxsize=1)
def _cfg() -> Config:
    return load()


@lru_cache(maxsize=4)
def _to_utm(epsg: int) -> Transformer:
    return Transformer.from_crs(WGS84, epsg, always_xy=True)


@lru_cache(maxsize=4)
def _to_wgs(epsg: int) -> Transformer:
    return Transformer.from_crs(epsg, WGS84, always_xy=True)


@lru_cache(maxsize=4)
def _proj(epsg: int) -> Proj:
    return Proj(CRS.from_epsg(epsg))


def lonlat_to_utm(lon, lat, epsg: int | None = None):
    """Transform lon/lat (scalars or arrays) to UTM easting/northing metres."""
    return _to_utm(epsg or _cfg().epsg).transform(lon, lat)


def utm_to_lonlat(e, n, epsg: int | None = None):
    return _to_wgs(epsg or _cfg().epsg).transform(e, n)


def utm_to_scene(e: float, n: float, h: float = 0.0, cfg: Config | None = None):
    """UTM metres (+ height) to scene metres (x, y, z) relative to the origin."""
    c = cfg or _cfg()
    return (e - c.origin_easting, h, -(n - c.origin_northing))


def scene_to_utm(x: float, y: float, z: float, cfg: Config | None = None):
    c = cfg or _cfg()
    return (x + c.origin_easting, -z + c.origin_northing, y)


def scale_factor(lon: float, lat: float, epsg: int | None = None) -> float:
    """UTM point scale factor k at a location (grid distance = k * ground distance)."""
    return _proj(epsg or _cfg().epsg).get_factors(lon, lat).meridional_scale


def ground_length(grid_length_m: float, lon: float, lat: float, height_m: float = 0.0,
                  epsg: int | None = None) -> float:
    """Convert a UTM grid length to true ground length at a given height.

    Uses the point scale factor at the segment midpoint plus the elevation
    factor (R + h) / R. Over a single road link this is exact to well under 1 mm.
    """
    k = scale_factor(lon, lat, epsg)
    earth_r = 6_371_000.0
    return grid_length_m / k * (earth_r + height_m) / earth_r


def chunk_key(e: float, n: float, size_m: int | None = None) -> tuple[int, int]:
    """Integer chunk indices (column, row) of the chunk containing a UTM point.

    Chunks are aligned to the UTM grid, so a chunk's south-west corner is
    (col * size, row * size) in absolute UTM metres. No lookup table needed.
    """
    s = size_m or _cfg().chunk_size_m
    return (math.floor(e / s), math.floor(n / s))


def chunk_origin(col: int, row: int, size_m: int | None = None) -> tuple[float, float]:
    s = size_m or _cfg().chunk_size_m
    return (col * s, row * s)
