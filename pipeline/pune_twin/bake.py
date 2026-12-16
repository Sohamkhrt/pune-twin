"""s10 bake: flat binary chunk files and graphs. No I/O beyond what the caller hands in.

Container (little endian, no compression, every array 8-byte aligned so a reader can memory-map it):
    "PTWC" | u32 version | u32 section count
    per section: name 16 bytes (NUL padded) | dtype 8 bytes | u64 element count | u64 byte offset
    payload
Coordinates inside a chunk are float32 metres relative to the chunk's south-west corner (grid metres).
"""
from __future__ import annotations

import struct

import numpy as np

MAGIC = b"PTWC"
VERSION = 1
DTYPES = {"u8": np.uint8, "u16": np.uint16, "u32": np.uint32, "i32": np.int32, "i64": np.int64, "f32": np.float32}
CODE = {np.dtype(v): k for k, v in DTYPES.items()}
HEADER = struct.Struct("<4sII")
ENTRY = struct.Struct("<16s8sQQ")
GRID_N = 51                      # ground and height samples per chunk edge (50 cells, both edges included)


def pack(sections: dict[str, np.ndarray]) -> bytes:
    for name, a in sections.items():
        if np.dtype(a.dtype) not in CODE or len(name.encode()) > 16:
            raise ValueError(f"bad section {name!r} ({a.dtype})")
    off = HEADER.size + ENTRY.size * len(sections)
    entries, blobs = [], []
    for name, a in sections.items():
        off += -off % 8
        b = np.ascontiguousarray(a).tobytes()
        entries.append(ENTRY.pack(name.encode(), CODE[np.dtype(a.dtype)].encode(), a.size, off))
        blobs.append((off, b))
        off += len(b)
    out = bytearray(HEADER.pack(MAGIC, VERSION, len(sections)) + b"".join(entries))
    for o, b in blobs:
        out += b"\0" * (o - len(out))
        out += b
    return bytes(out)


def unpack(data: bytes | memoryview) -> dict[str, np.ndarray]:
    """Read a chunk file back; raises ValueError for anything malformed (offsets, sizes, dtypes)."""
    if len(data) < HEADER.size:
        raise ValueError("truncated header")
    magic, version, n = HEADER.unpack_from(data, 0)
    if magic != MAGIC or version != VERSION:
        raise ValueError("not a chunk file")
    if HEADER.size + ENTRY.size * n > len(data):
        raise ValueError("truncated section table")
    out = {}
    for i in range(n):
        name, code, count, off = ENTRY.unpack_from(data, HEADER.size + ENTRY.size * i)
        key = code.rstrip(b"\0").decode(errors="replace")
        if key not in DTYPES:
            raise ValueError(f"unknown dtype {key!r}")
        dt = np.dtype(DTYPES[key])
        if off % 8 or off + count * dt.itemsize > len(data) or count > len(data):
            raise ValueError("section outside file")
        out[name.rstrip(b"\0").decode(errors="replace")] = np.frombuffer(data, dtype=dt, count=count, offset=off)
    return out


def chunk_ids(xs: np.ndarray, ys: np.ndarray, size_m: float) -> tuple[np.ndarray, np.ndarray]:
    return np.floor(xs / size_m).astype(np.int64), np.floor(ys / size_m).astype(np.int64)


def group_by_chunk(cx: np.ndarray, cy: np.ndarray) -> dict[tuple[int, int], np.ndarray]:
    """Feature indices per (cx, cy)."""
    if not len(cx):
        return {}
    key = np.stack([cx, cy], axis=1)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    order = np.argsort(inv, kind="stable")
    cuts = np.cumsum(np.bincount(inv))[:-1]
    return {(int(u[0]), int(u[1])): idx for u, idx in zip(uniq, np.split(order, cuts))}


def polylines(parts: list[np.ndarray], origin: tuple[float, float]) -> dict[str, np.ndarray]:
    """Flat vertex storage for variable-length polylines: float32 xy relative to origin, start and count per part."""
    counts = np.array([len(p) for p in parts], dtype=np.uint32)
    start = np.concatenate([[0], np.cumsum(counts)[:-1]]).astype(np.uint32) if len(parts) else np.zeros(0, np.uint32)
    xy = (np.concatenate(parts) - np.array(origin)).astype(np.float32).ravel() if parts else np.zeros(0, np.float32)
    return {"start": start, "count": counts, "xy": xy}


def height_field(xs: np.ndarray, ys: np.ndarray, values: np.ndarray, origin: tuple[float, float], size_m: float) -> np.ndarray:
    """Max value per cell on the GRID_N x GRID_N sample grid (cells centred on the samples), 0 where empty."""
    out = np.zeros((GRID_N, GRID_N), np.float32)
    step = size_m / (GRID_N - 1)
    c = np.clip(np.rint((xs - origin[0]) / step).astype(int), 0, GRID_N - 1)
    r = np.clip(np.rint((ys - origin[1]) / step).astype(int), 0, GRID_N - 1)
    np.maximum.at(out, (r, c), values.astype(np.float32))
    return out
