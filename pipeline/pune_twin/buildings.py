"""s06 buildings: height, use class and nearest walk and drive access. No I/O beyond the defaults file."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import numpy as np
import shapely

from pune_twin.roads.attrs import parse_width

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "building_defaults.toml"

USE_CLASSES = ["residential_society", "residential", "dense_settlement", "it_park", "commercial", "industrial",
               "education", "hospital", "government", "cantonment", "other"]
IT_NAME = re.compile(r"\b(it|software|tech|technology|infotech|cyber|tcs|infosys|wipro|cognizant)\b", re.I)
SMALL_DENSE_M2 = 80.0


def load_defaults(path: Path = DEFAULTS_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def _float(v) -> float | None:
    try:
        x = float(str(v).strip())
    except ValueError:
        return None
    return x if x > 0 else None


def height(tags: dict, area_m2: float, d: dict) -> tuple[float, str, float | None]:
    """(height in m, source "tag"|"levels"|"default", storeys or None)."""
    levels = _float(tags.get("building:levels"))
    h = parse_width(str(tags.get("height", "")))
    if h and h > 0:
        return h, "tag", levels
    if levels:
        roof_levels = _float(tags.get("roof:levels")) or 0.0
        return levels * d["levels_m"] + roof_levels * d["levels_m"] + d["roof_m"], "levels", levels
    if area_m2 < d["tiny_area_m2"]:
        return d["tiny_height_m"], "default", None
    h = d["height_by_type"].get(tags.get("building", "yes"), d["default_height_m"])
    if area_m2 >= d["large_area"]["min_area_m2"]:
        h += d["large_area"]["extra_height_m"]
    return h, "default", None


def _tag_use(tags: dict) -> str | None:
    b, am, off = tags.get("building"), tags.get("amenity"), tags.get("office")
    if am in ("hospital", "clinic") or b == "hospital":
        return "hospital"
    if am in ("school", "college", "university", "kindergarten") or b in ("school", "university", "college"):
        return "education"
    if off == "government" or b in ("government", "civic", "public") or am in ("townhall", "courthouse", "police"):
        return "government"
    if tags.get("military") or b == "military":
        return "cantonment"
    if off in ("it", "company") and IT_NAME.search(tags.get("name", "") + " " + str(tags.get("operator", ""))):
        return "it_park"
    if off and IT_NAME.search(tags.get("name", "")):
        return "it_park"
    if b in ("industrial", "warehouse", "factory", "manufacture"):
        return "industrial"
    if b in ("commercial", "retail", "office", "hotel", "supermarket") or off or tags.get("shop"):
        return "commercial"
    if b == "apartments":
        return "residential_society"
    if b in ("residential", "house", "detached", "dormitory", "terrace", "semidetached_house", "bungalow"):
        return "residential"
    return None


LANDUSE_USE = {"commercial": "commercial", "retail": "commercial", "industrial": "industrial",
               "military": "cantonment", "education": "education", "residential": "residential"}


def _landuse_use(tags: dict) -> str | None:
    am = tags.get("amenity")
    if am in ("hospital", "clinic"):
        return "hospital"
    if am in ("school", "college", "university"):
        return "education"
    if am in ("townhall", "courthouse", "police") or tags.get("office") == "government":
        return "government"
    return LANDUSE_USE.get(tags.get("landuse", ""))


def classify(tags: dict, area_m2: float, landuse: str | None) -> tuple[str, str]:
    """(use class, "tag"|"landuse"|"default"). A building's own tags beat the polygon it sits in."""
    u = _tag_use(tags)
    if u:
        return u, "tag"
    if landuse == "residential":
        return ("dense_settlement" if area_m2 < SMALL_DENSE_M2 else "residential"), "landuse"
    if landuse:
        return landuse, "landuse"
    return "other", "default"


def landuse_for(centroids: np.ndarray, polys: list, uses: list[str | None]) -> list[str | None]:
    """Use of the smallest landuse polygon containing each centroid point (None if none)."""
    out: list[str | None] = [None] * len(centroids)
    if not polys or not len(centroids):
        return out
    tree = shapely.STRtree(polys)
    bi, pi = tree.query(centroids, predicate="within")   # (input index, polygon index)
    best: dict[int, tuple[float, str]] = {}
    for p, b in zip(pi, bi):
        if uses[p] is None:
            continue
        a = polys[p].area
        if b not in best or a < best[b][0]:
            best[b] = (a, uses[p])
    for b, (_, u) in best.items():
        out[b] = u
    return out


def snap_nearest(points, targets: list, max_m: float) -> tuple[np.ndarray, np.ndarray]:
    """(target index, distance) per point; -1 and inf beyond max_m."""
    idx = np.full(len(points), -1)
    dist = np.full(len(points), np.inf)
    if not targets or not len(points):
        return idx, dist
    tree = shapely.STRtree(targets)
    pi, ti = tree.query_nearest(points, max_distance=max_m, all_matches=False)
    idx[pi] = ti
    dist[pi] = shapely.distance(points[pi], np.asarray(targets, dtype=object)[ti])
    return idx, dist
