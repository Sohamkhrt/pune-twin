"""s03 step 2: per-link attributes from OSM tags, filled from defaults, with provenance.

Every attribute that can be guessed has a `src_<attr>` value: "osm" (tag on this direction),
"derived" (computed from other tags) or "default" (from config/road_defaults.toml).
"""
from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..config import REPO_ROOT
from .model import Link, RoadWay
from .topology import directions

log = logging.getLogger(__name__)
DEFAULTS_PATH = REPO_ROOT / "config" / "road_defaults.toml"
LINK_PARENTS = ("motorway", "trunk", "primary", "secondary", "tertiary")
WIDTH_WARN_RATIO = 0.30
_NUM = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([a-z/ ]*)\s*$", re.I)
_unknown_speeds: set[str] = set()


@dataclass(frozen=True)
class ClassDefaults:
    lanes_per_dir: int
    speed_kmh: float
    lane_width_m: float


def load_defaults(path: Path = DEFAULTS_PATH) -> dict[str, ClassDefaults]:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    out = {k: ClassDefaults(int(v["lanes_per_dir"]), float(v["speed_kmh"]), float(v["lane_width_m"]))
           for k, v in raw.items()}
    for parent in LINK_PARENTS:
        if parent in out:
            out.setdefault(f"{parent}_link", ClassDefaults(1, 30.0, out[parent].lane_width_m))
    return out


def _num(s: str) -> tuple[float, str] | None:
    m = _NUM.match(s or "")
    return (float(m.group(1).replace(",", ".")), m.group(2).strip().lower()) if m else None


def parse_maxspeed(s: str) -> float | None:
    """km/h from a maxspeed tag; None for empty or symbolic values such as 'IN:urban'."""
    v = _num(s)
    if v is None:
        if s and s not in _unknown_speeds:
            _unknown_speeds.add(s)
            log.warning("unknown maxspeed %r, using the class default", s)
        return None
    n, unit = v
    if n <= 0:
        return None
    if unit in ("", "km/h", "kmh", "kph"):
        return n
    if unit == "mph":
        return n * 1.609344
    return None


def parse_width(s: str) -> float | None:
    v = _num(s)
    return v[0] if v and v[1] in ("", "m") else None


def parse_lanes(s: str) -> int | None:
    """Lane count; 'a;b' (lanes that vary along the way) takes the larger. Below 1 is None."""
    vals = [int(p) for p in (s or "").split(";") if p.strip().isascii() and p.strip().isdigit()]
    return max(vals) if vals and max(vals) >= 1 else None


def parse_layer(s: str) -> int | None:
    """OSM layer as an int; None for anything else ('1;2', '--1', '²')."""
    try:
        return int(s.strip()) if s and s.strip().lstrip("-").isascii() else None
    except ValueError:
        return None


def unknown_speeds() -> list[str]:
    return sorted(_unknown_speeds)


def _lanes(link: Link, tags: dict, dirs: list[int], d: ClassDefaults) -> tuple[int, str, int]:
    """(lanes on this link, source, lanes in both directions on the way)."""
    side = "forward" if link.dir == 1 else "backward"
    two_way = len(dirs) == 2
    total = parse_lanes(tags.get("lanes", ""))
    own = parse_lanes(tags.get(f"lanes:{side}", "")) if two_way else None
    if own is not None:
        other = parse_lanes(tags.get(f"lanes:{'backward' if side == 'forward' else 'forward'}", ""))
        return own, "osm", total or own + (other if other is not None else own)
    if total is not None:
        if not two_way:
            return total, "osm", total
        other_side = "backward" if side == "forward" else "forward"
        other = parse_lanes(tags.get(f"lanes:{other_side}", ""))
        if other is not None and total > other:
            return total - other, "derived", total   # lanes minus the other side's tagged lanes
        fwd = max(1, (total + 1) // 2)
        bwd = max(1, total // 2)
        return (fwd if link.dir == 1 else bwd), "derived", total
    n = d.lanes_per_dir
    return n, "default", n * len(dirs)


def assign(link: Link, way: RoadWay, defaults: dict[str, ClassDefaults]) -> dict:
    tags = way.tags
    hw = tags.get("highway", "unclassified")
    d = defaults.get(hw) or defaults["unclassified"]
    dirs = directions(tags)
    lanes, src_lanes, total_lanes = _lanes(link, tags, dirs, d)

    side = "forward" if link.dir == 1 else "backward"
    speed = parse_maxspeed(tags.get(f"maxspeed:{side}", "")) or parse_maxspeed(tags.get("maxspeed", ""))
    src_speed = "osm" if speed is not None else "default"
    speed = speed if speed is not None else d.speed_kmh

    computed = total_lanes * d.lane_width_m
    tagged = parse_width(tags.get("width", ""))
    if tagged is not None:
        width, src_width = tagged, "osm"
        warn = abs(tagged - computed) / computed > WIDTH_WARN_RATIO
    else:
        width, src_width, warn = computed, ("default" if src_lanes == "default" else "derived"), False

    return {
        "highway": hw, "name": tags.get("name"),
        "lanes": lanes, "speed_kmh": speed, "width_m": width, "lane_width_m": d.lane_width_m,
        "surface": tags.get("surface"), "bridge": tags.get("bridge", "no") not in ("no", ""),
        "tunnel": tags.get("tunnel", "no") not in ("no", ""),
        "layer": parse_layer(tags.get("layer", "")) or 0,
        "roundabout": tags.get("junction") in ("roundabout", "circular"),
        "src_lanes": src_lanes, "src_speed_kmh": src_speed, "src_width_m": src_width,
        "width_warning": warn,
    }
