"""s09 attribute layers: defaults by road class and land use, plus the little OSM evidence there is."""
from __future__ import annotations

import tomllib
from collections import Counter
from pathlib import Path

import numpy as np
import shapely

from pune_twin.buildings import snap_nearest

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "layer_defaults.toml"
FIELDS = ["encroachment", "parking", "potholes_per_km", "footpath_quality", "lighting"]
UNIT_FIELDS = {"encroachment", "parking", "footpath_quality", "lighting"}   # clamped to 0..1


def load_defaults(path: Path = DEFAULTS_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def link_values(highway: str, use: str | None, d: dict) -> dict[str, float] | None:
    """Default layer values for a road class, scaled by land use. None for classes with no defaults."""
    cls = d["class"].get(highway.removesuffix("_link"))
    if cls is None:
        return None
    mult = d["use"].get(use or "", {})
    out = {}
    for k in FIELDS:
        v = cls[k] * mult.get(k, 1.0)
        out[k] = min(max(v, 0.0), 1.0) if k in UNIT_FIELDS else max(v, 0.0)
    return out


def dominant_use(link_ids: list[int], uses: list[str]) -> dict[int, str]:
    """The most common building use class per link, ignoring 'other' unless it is all there is."""
    by: dict[int, Counter] = {}
    for l, u in zip(link_ids, uses):
        if l >= 0:
            by.setdefault(l, Counter())[u] += 1
    out = {}
    for l, c in by.items():
        known = Counter({k: v for k, v in c.items() if k != "other"})
        out[l] = (known or c).most_common(1)[0][0]
    return out


def lamps_per_100m(link_geoms: list, lamps: np.ndarray, reach_m: float) -> np.ndarray:
    """Mapped street lamps within reach of each link, per 100 m of link."""
    n = np.zeros(len(link_geoms))
    if not len(lamps) or not link_geoms:
        return n
    tree = shapely.STRtree(lamps)
    li, _ = tree.query(np.asarray(link_geoms, dtype=object), predicate="dwithin", distance=reach_m)
    np.add.at(n, li, 1)
    length = np.maximum(shapely.length(np.asarray(link_geoms, dtype=object)), 1.0)
    return n / length * 100.0


def shelter_quality(tags: dict, d: dict) -> tuple[float, str]:
    """(quality 0..1, "mapped"|"default") for a bus stop."""
    s = tags.get("shelter")
    if s == "yes":
        return d["shelter"]["mapped"], "mapped"
    if s == "no":
        return 0.0, "mapped"
    return d["shelter"]["unmapped"], "default"


def snap_stops(stops: list, link_geoms: list, max_m: float) -> tuple[np.ndarray, np.ndarray]:
    return snap_nearest(np.asarray(stops, dtype=object), link_geoms, max_m)
