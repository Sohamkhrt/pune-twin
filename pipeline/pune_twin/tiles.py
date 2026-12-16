"""Vector tiles for the 2D overview map: a small Mapbox Vector Tile encoder and a PMTiles writer.

No MVT library is used (mapbox-vector-tile needs a C compiler to install); the format is a few protobuf
messages. Lines and points only. Geometry is projected to Web Mercator, clipped per tile, and quantised to
a 4096 grid.
"""
from __future__ import annotations

import gzip
import struct
from pathlib import Path

import numpy as np
import shapely
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import write as pm_write
from pyproj import Transformer

EXTENT = 4096
MERC = 20037508.342789244           # half the Web Mercator world width, m
MARGIN = 0.05                       # clip this fraction beyond the tile so lines do not break at the edge


# --- protobuf pieces -------------------------------------------------------------------------------

def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def _field(num: int, wire: int, payload: bytes) -> bytes:
    return varint(num << 3 | wire) + payload


def _bytes_field(num: int, data: bytes) -> bytes:
    return _field(num, 2, varint(len(data)) + data)


def _packed(num: int, values: list[int]) -> bytes:
    return _bytes_field(num, b"".join(varint(v) for v in values))


def line_commands(parts: list[np.ndarray]) -> list[int]:
    """MVT geometry commands for lines (each part an (n, 2) int array, n >= 2)."""
    out, cx, cy = [], 0, 0
    for p in parts:
        out += [1 | 1 << 3, zigzag(int(p[0, 0]) - cx), zigzag(int(p[0, 1]) - cy)]
        cx, cy = int(p[0, 0]), int(p[0, 1])
        out.append(2 | (len(p) - 1) << 3)
        for x, y in p[1:]:
            out += [zigzag(int(x) - cx), zigzag(int(y) - cy)]
            cx, cy = int(x), int(y)
    return out


def point_commands(pts: np.ndarray) -> list[int]:
    out, cx, cy = [1 | len(pts) << 3], 0, 0
    for x, y in pts:
        out += [zigzag(int(x) - cx), zigzag(int(y) - cy)]
        cx, cy = int(x), int(y)
    return out


def _value(v) -> bytes:
    if isinstance(v, bool):
        return _field(7, 0, varint(int(v)))
    if isinstance(v, int):
        return _field(4, 0, varint(zigzag(v))) if v < 0 else _field(5, 0, varint(v))
    if isinstance(v, float):
        return _field(3, 1, struct.pack("<d", v))
    return _bytes_field(1, str(v).encode())


def encode_layer(name: str, features: list[tuple[int, list[int], dict]]) -> bytes:
    """features: (geometry type 1 point / 2 line, commands, properties)."""
    keys: dict[str, int] = {}
    vals: dict[tuple, int] = {}
    body = _field(15, 0, varint(2)) + _bytes_field(1, name.encode())
    for gtype, cmds, props in features:
        tags = []
        for k, v in props.items():
            ki = keys.setdefault(k, len(keys))
            vi = vals.setdefault((type(v).__name__, v), len(vals))
            tags += [ki, vi]
        feat = (_packed(2, tags) if tags else b"") + _field(3, 0, varint(gtype)) + _packed(4, cmds)
        body += _bytes_field(2, feat)
    for k in keys:
        body += _bytes_field(3, k.encode())
    for (_, v) in vals:
        body += _bytes_field(4, _value(v))
    return body + _field(5, 0, varint(EXTENT))


def encode_tile(layers: dict[str, list]) -> bytes:
    return b"".join(_bytes_field(3, encode_layer(n, f)) for n, f in layers.items() if f)


# --- tiling --------------------------------------------------------------------------------------

def tile_box(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    span = 2 * MERC / 2 ** z
    return -MERC + x * span, MERC - (y + 1) * span, -MERC + (x + 1) * span, MERC - y * span


def tiles_of(bounds: np.ndarray, z: int) -> list[tuple[int, int, int]]:
    """For each (minx, miny, maxx, maxy) row, the index of the feature and the tiles it touches at zoom z."""
    span = 2 * MERC / 2 ** z
    n = 2 ** z
    x0 = np.clip(np.floor((bounds[:, 0] + MERC) / span), 0, n - 1).astype(int)
    x1 = np.clip(np.floor((bounds[:, 2] + MERC) / span), 0, n - 1).astype(int)
    y0 = np.clip(np.floor((MERC - bounds[:, 3]) / span), 0, n - 1).astype(int)
    y1 = np.clip(np.floor((MERC - bounds[:, 1]) / span), 0, n - 1).astype(int)
    return [(i, x, y) for i in range(len(bounds)) for x in range(x0[i], x1[i] + 1) for y in range(y0[i], y1[i] + 1)]


def quantise(coords: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    x0, y0, x1, y1 = box
    q = np.empty(coords.shape, np.int64)
    q[:, 0] = np.round((coords[:, 0] - x0) / (x1 - x0) * EXTENT)
    q[:, 1] = np.round((y1 - coords[:, 1]) / (y1 - y0) * EXTENT)
    keep = np.ones(len(q), bool)
    keep[1:] = (np.diff(q, axis=0) != 0).any(axis=1)          # drop repeated points
    return q[keep]


def to_mercator(geoms: np.ndarray, epsg: int) -> np.ndarray:
    tr = Transformer.from_crs(epsg, 3857, always_xy=True)
    return shapely.transform(geoms, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))


def tile_layer(geoms: np.ndarray, props: list[dict], idx: list[int], box) -> list[tuple[int, list[int], dict]]:
    """Clip the chosen features (indices into geoms) to one tile and encode them."""
    x0, y0, x1, y1 = box
    mx, my = (x1 - x0) * MARGIN, (y1 - y0) * MARGIN
    out = []
    for i in idx:
        g = geoms[i]
        if g.geom_type == "Point":
            if x0 <= g.x < x1 and y0 <= g.y < y1:
                out.append((1, point_commands(quantise(np.array([[g.x, g.y]]), box)), props[i]))
            continue
        clipped = shapely.clip_by_rect(g, x0 - mx, y0 - my, x1 + mx, y1 + my)
        parts = [p for p in getattr(clipped, "geoms", [clipped]) if not p.is_empty and p.geom_type == "LineString"]
        arrs = [a for a in (quantise(np.asarray(p.coords), box) for p in parts) if len(a) >= 2]
        if arrs:
            out.append((2, line_commands(arrs), props[i]))
    return out


def write_pmtiles(path: Path, layers: dict[str, dict], bounds_lonlat: tuple[float, float, float, float],
                  min_zoom: int, max_zoom: int, name: str = "pune-twin overview") -> int:
    """layers: name -> {"geoms": mercator geometries, "props": [dict], "min_zoom": [int per feature]}.
    A feature appears from its own min_zoom upward. Returns the number of tiles written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tiles: dict[int, bytes] = {}
    for z in range(min_zoom, max_zoom + 1):
        per_tile: dict[tuple[int, int], dict[str, list[int]]] = {}
        for lname, L in layers.items():
            use = np.nonzero(np.asarray(L["min_zoom"]) <= z)[0]
            if not len(use):
                continue
            for k, x, y in tiles_of(shapely.bounds(L["geoms"][use]), z):
                per_tile.setdefault((x, y), {}).setdefault(lname, []).append(int(use[k]))
        for (x, y), by_layer in per_tile.items():
            box = tile_box(z, x, y)
            data = encode_tile({n: tile_layer(layers[n]["geoms"], layers[n]["props"], ix, box) for n, ix in by_layer.items()})
            if data:
                tiles[zxy_to_tileid(z, x, y)] = gzip.compress(data, 6)
    w, s, e, n = bounds_lonlat
    header = {"tile_type": TileType.MVT, "tile_compression": Compression.GZIP, "min_zoom": min_zoom, "max_zoom": max_zoom,
              "min_lon_e7": int(w * 1e7), "min_lat_e7": int(s * 1e7), "max_lon_e7": int(e * 1e7), "max_lat_e7": int(n * 1e7),
              "center_zoom": min_zoom, "center_lon_e7": int((w + e) / 2 * 1e7), "center_lat_e7": int((s + n) / 2 * 1e7)}
    meta = {"name": name, "format": "pbf", "vector_layers": [{"id": n, "fields": {}} for n in layers]}
    with pm_write(str(path)) as pw:
        for tid in sorted(tiles):
            pw.write_tile(tid, tiles[tid])
        pw.finalize(header, meta)
    return len(tiles)
