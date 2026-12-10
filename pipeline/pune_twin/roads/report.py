"""s03 coverage report: how much of the road data is guessed, per grid cell.

Ward boundaries are not staged yet, so the report uses square grid cells (default 2 km,
the R2 chunk group size). Minor links (service, track) are left out.
"""
from __future__ import annotations

import math
from collections import defaultdict

from shapely.geometry import box

from .model import Link


def coverage(links: list[Link], link_attrs: list[dict], cell_m: float = 2000.0) -> list[dict]:
    """One row per grid cell with main-road links: link count and the share of links whose
    lanes, speed and width came from defaults. Cells keyed by their south-west corner."""
    acc: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for l, a in zip(links, link_attrs):
        if l.is_minor:
            continue
        mx, my = l.coords[len(l.coords) // 2]
        key = (math.floor(mx / cell_m), math.floor(my / cell_m))
        c = acc[key]
        c[0] += 1
        c[1] += a["src_lanes"] == "default"
        c[2] += a["src_speed_kmh"] == "default"
        c[3] += a["src_width_m"] == "default"
    rows = []
    for (cx, cy), (n, dl, ds, dw) in sorted(acc.items()):
        rows.append({"cell_x": cx, "cell_y": cy, "links": n,
                     "default_lanes": dl / n, "default_speed": ds / n, "default_width": dw / n,
                     "geom": box(cx * cell_m, cy * cell_m, (cx + 1) * cell_m, (cy + 1) * cell_m)})
    return rows
