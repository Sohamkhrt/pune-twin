"""s03 step 5: lane centrelines, kerb lines and stop lines from the trimmed links.

Traffic keeps left. A link's geometry runs in its travel direction, so on a two-way road its
lanes sit to the left of the way centreline. One-way roads are centred on the way.
Offsets use shapely's convention: positive = left of the line's direction.
"""
from __future__ import annotations

import shapely
from shapely.geometry import LineString


def _offset(line: LineString, d: float) -> LineString:
    """Line offset by d metres; on tight curves keeps the longest clean piece."""
    if d == 0:
        return line
    g = shapely.offset_curve(line, d, join_style="mitre", mitre_limit=3.0)
    parts = [p for p in getattr(g, "geoms", [g]) if not p.is_empty]
    if not parts:
        return line
    best = max(parts, key=lambda p: p.length)
    if not best.is_simple:
        best = LineString(shapely.simplify(best, 0.5).coords)
    return best


def _lane_offsets(lanes: int, lane_width: float, oneway: bool, total: int | None = None) -> list[float]:
    """Offsets of lane centres, index 0 = kerbside (leftmost). On a two-way road the left kerb
    is at half of `total` (lanes in both directions; default: the same count each way)."""
    if oneway:
        return [((lanes - 1) / 2 - k) * lane_width for k in range(lanes)]
    half = (total if total else 2 * lanes) / 2
    return [(half - k - 0.5) * lane_width for k in range(lanes)]


def lane_centrelines(geom: LineString, lanes: int, lane_width: float, oneway: bool,
                     total: int | None = None) -> list[LineString]:
    return [_offset(geom, d) for d in _lane_offsets(lanes, lane_width, oneway, total)]


def kerbs(way_geom: LineString, width_m: float) -> tuple[LineString, LineString]:
    """(left, right) kerb lines at half the carriageway width."""
    return _offset(way_geom, width_m / 2), _offset(way_geom, -width_m / 2)


def stop_line(geom: LineString, lanes: int, lane_width: float, oneway: bool,
              junction_poly, total: int | None = None) -> LineString | None:
    """Across the approach lanes at the link's end, where it meets the junction shape."""
    if junction_poly is None:
        return None
    (x0, y0), (x1, y1) = geom.coords[-2], geom.coords[-1]
    length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 or 1.0
    nx, ny = -(y1 - y0) / length, (x1 - x0) / length   # unit normal to the left
    if oneway:
        a, b = -lanes * lane_width / 2, lanes * lane_width / 2
    else:
        b = (total if total else 2 * lanes) * lane_width / 2   # left kerb
        a = b - lanes * lane_width
    return LineString([(x1 + nx * a, y1 + ny * a), (x1 + nx * b, y1 + ny * b)])
