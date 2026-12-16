"""Shared pieces of the per-cell coverage reports (s03, s04, s05): grid cells and their output files."""
from __future__ import annotations

import math
from pathlib import Path

from shapely import wkb
from shapely.geometry import box

from . import geoparquet

CELL_M = 2000.0   # the R2 chunk group size; ward boundaries are not staged yet


def cell_key(x: float, y: float, cell_m: float = CELL_M) -> tuple[int, int]:
    return math.floor(x / cell_m), math.floor(y / cell_m)


def cell_box(key: tuple[int, int], cell_m: float = CELL_M):
    return box(key[0] * cell_m, key[1] * cell_m, (key[0] + 1) * cell_m, (key[1] + 1) * cell_m)


def write_cells(out: Path, stem: str, cells: list[dict], epsg: int) -> None:
    """`<stem>.parquet` (cell polygons) and `<stem>.csv` (same rows without the geometry)."""
    keys = [k for k in cells[0] if k != "geom"] if cells else []
    geoparquet.write(out / f"{stem}.parquet", {k: [c[k] for c in cells] for k in keys},
                     [wkb.dumps(c["geom"]) for c in cells], epsg, ["Polygon"])
    with open(out / f"{stem}.csv", "w", encoding="utf-8", newline="") as f:
        f.write(",".join(keys) + "\n")
        for c in cells:
            f.write(",".join(f"{c[k]:.3f}" if isinstance(c[k], float) else str(c[k]) for k in keys) + "\n")


def remove_cells(out: Path, stem: str) -> None:
    for ext in ("parquet", "csv"):
        (out / f"{stem}.{ext}").unlink(missing_ok=True)   # stale output of an earlier run
