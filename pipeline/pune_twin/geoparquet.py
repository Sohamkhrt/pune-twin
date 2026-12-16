"""Minimal GeoParquet 1.1 writer (WKB geometry + `geo` metadata) on pyarrow.

Kept tiny on purpose: no GeoPandas dependency, and DuckDB, QGIS and
GeoPandas can all read the output.
"""
from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


def write_rows(path: Path, rows: list[dict], epsg: int, geometry_types: list[str] | None = None,
               default_type: str = "Polygon") -> int:
    """Write dict rows whose "geom" key holds a shapely geometry; every other key becomes a column."""
    from shapely import wkb
    keys = [k for k in rows[0] if k != "geom"] if rows else []
    types = geometry_types or sorted({r["geom"].geom_type for r in rows}) or [default_type]
    return write(path, {k: [r[k] for r in rows] for k in keys}, [wkb.dumps(r["geom"]) for r in rows], epsg, types)


def write(path: Path, columns: dict[str, list], geometry_wkb: list[bytes], epsg: int,
          geometry_types: list[str], bbox: tuple[float, float, float, float] | None = None) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table({**columns, "geometry": pa.array(geometry_wkb, type=pa.binary())})
    geo = {
        "version": "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": geometry_types,
                "crs": {"id": {"authority": "EPSG", "code": epsg}},
                **({"bbox": list(bbox)} if bbox else {}),
            }
        },
    }
    meta = dict(table.schema.metadata or {})
    meta[b"geo"] = json.dumps(geo).encode()
    pq.write_table(table.replace_schema_metadata(meta), path, compression="zstd")
    return table.num_rows
