"""s07 terrain: Copernicus DSM warped to a UTM grid, lowered to bare ground, plus structure heights."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rasterio
from rasterio import features
from rasterio.fill import fillnodata
from rasterio.transform import Affine, from_origin
from rasterio.warp import Resampling, reproject

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "terrain.toml"
NODATA = -9999.0


def load_defaults(path: Path = DEFAULTS_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


@dataclass
class Grid:
    z: np.ndarray           # float32 (rows, cols), NODATA where unknown
    transform: Affine       # north-up, UTM metres

    def sample(self, xs, ys) -> np.ndarray:
        """Bilinear elevation at UTM points; NaN outside the grid or where a neighbour is NODATA."""
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        res = self.transform.a
        c = (xs - self.transform.c) / res - 0.5
        r = (self.transform.f - ys) / res - 0.5
        c0, r0 = np.floor(c).astype(int), np.floor(r).astype(int)
        out = np.full(xs.shape, np.nan)
        ok = (c0 >= 0) & (r0 >= 0) & (c0 + 1 < self.z.shape[1]) & (r0 + 1 < self.z.shape[0])
        if not ok.any():
            return out
        fc, fr = (c - c0)[ok], (r - r0)[ok]
        a, b = c0[ok], r0[ok]
        q = [self.z[b, a], self.z[b, a + 1], self.z[b + 1, a], self.z[b + 1, a + 1]]
        v = (q[0] * (1 - fc) * (1 - fr) + q[1] * fc * (1 - fr) + q[2] * (1 - fc) * fr + q[3] * fc * fr)
        bad = np.any([x == NODATA for x in q], axis=0)
        v = v.astype(float)
        v[bad] = np.nan
        out[ok] = v
        return out


def grid_for(bounds: tuple[float, float, float, float], res_m: float, margin_m: float) -> tuple[Affine, int, int]:
    """North-up grid covering bounds (UTM min e, min n, max e, max n) plus margin, snapped to res_m."""
    e0 = np.floor((bounds[0] - margin_m) / res_m) * res_m
    n1 = np.ceil((bounds[3] + margin_m) / res_m) * res_m
    e1 = np.ceil((bounds[2] + margin_m) / res_m) * res_m
    n0 = np.floor((bounds[1] - margin_m) / res_m) * res_m
    return from_origin(e0, n1, res_m, res_m), int(round((n1 - n0) / res_m)), int(round((e1 - e0) / res_m))


def warp_dem(tiles: list[Path], transform: Affine, rows: int, cols: int, epsg: int) -> Grid:
    """Bilinear warp of every tile into one grid; cells no tile covers stay NODATA."""
    z = np.full((rows, cols), NODATA, dtype=np.float32)
    for t in tiles:
        with rasterio.open(t) as src:
            reproject(source=rasterio.band(src, 1), destination=z, dst_transform=transform,
                      dst_crs=f"EPSG:{epsg}", resampling=Resampling.bilinear, src_nodata=src.nodata,
                      dst_nodata=NODATA, init_dest_nodata=False)
    return Grid(z, transform)


def cover_mask(grid: Grid, polygons: list, lines: list, half_widths: list[float]) -> np.ndarray:
    """Cells covered by building footprints or by road corridors (line buffered by half its width)."""
    shapes = [(p, 1) for p in polygons]
    shapes += [(l.buffer(max(w, 1.0)), 1) for l, w in zip(lines, half_widths)]
    if not shapes:
        return np.zeros(grid.z.shape, bool)
    m = features.rasterize(shapes, out_shape=grid.z.shape, transform=grid.transform, fill=0, dtype="uint8",
                           all_touched=True)
    return m.astype(bool)


def bare_earth(grid: Grid, covered: np.ndarray, search_m: float) -> Grid:
    """Replace covered cells by ground interpolated from uncovered neighbours; never raises a cell."""
    valid = (~covered) & (grid.z != NODATA)
    src = np.where(valid, grid.z, NODATA).astype(np.float32)
    filled = fillnodata(src, mask=valid.astype(np.uint8), max_search_distance=max(1, int(search_m / grid.transform.a)),
                        smoothing_iterations=1)
    z = grid.z.copy()
    take = covered & (filled != NODATA) & (grid.z != NODATA)
    z[take] = np.minimum(grid.z[take], filled[take])
    return Grid(z, grid.transform)


def structure_z(g: Grid, ends: np.ndarray, kind: str, layer: int, clearance_m: float) -> np.ndarray:
    """Deck or tunnel heights at link ends (n x 2 UTM points): ground plus (or minus) clearance per layer step."""
    steps = max(abs(layer), 1)
    sign = -1.0 if kind in ("tunnel", "underpass") else 1.0
    return g.sample(ends[:, 0], ends[:, 1]) + sign * steps * clearance_m


def structure_kind(bridge: bool, tunnel: bool, layer: int) -> str | None:
    if tunnel:
        return "tunnel"
    if bridge:
        return "bridge"
    if layer > 0:
        return "elevated"
    if layer < 0:
        return "underpass"
    return None


def write_tif(path: Path, g: Grid, epsg: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=g.z.shape[0], width=g.z.shape[1], count=1,
                       dtype="float32", crs=f"EPSG:{epsg}", transform=g.transform, nodata=NODATA,
                       compress="deflate", tiled=True) as dst:
        dst.write(g.z, 1)


def read_tif(path: Path) -> Grid:
    with rasterio.open(path) as src:
        return Grid(src.read(1), src.transform)
