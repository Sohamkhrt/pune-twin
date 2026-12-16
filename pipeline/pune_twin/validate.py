"""s11 validation checks. Each check returns {"name", "status": pass|fail|skipped, "detail": str, ...}."""
from __future__ import annotations

from pune_twin.config import load_toml
from collections import Counter
from pathlib import Path

import numpy as np
from pyproj import Geod

from pune_twin import crs

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "validate.toml"
GEOD = Geod(ellps="WGS84")


def load_defaults(path: Path = DEFAULTS_PATH) -> dict:
    return load_toml(path)


def result(name: str, status: str, detail: str, **extra) -> dict:
    return {"name": name, "status": status, "detail": detail, **extra}


def geodesic_length_m(coords: np.ndarray, epsg: int) -> float:
    """Length of a UTM polyline on the WGS 84 ellipsoid."""
    lon, lat = crs.utm_to_lonlat(coords[:, 0], coords[:, 1], epsg)
    return float(GEOD.line_length(lon, lat))


def check_lengths(lengths_ground: list[float], polylines: list[np.ndarray], epsg: int, n: int, tol: float,
                  seed: int) -> dict:
    """Sampled link lengths (as stored) against geodesic measurements of the same geometry."""
    pool = [i for i, l in enumerate(lengths_ground) if l and l > 5.0]
    if not pool:
        return result("road lengths vs geodesic", "fail", "no links to sample")
    pick = np.random.default_rng(seed).choice(pool, size=min(n, len(pool)), replace=False)
    errs = np.array([abs(lengths_ground[i] - geodesic_length_m(polylines[i], epsg)) / lengths_ground[i] for i in pick])
    bad = int((errs > tol).sum())
    return result("road lengths vs geodesic", "fail" if bad else "pass",
                  f"{len(pick)} links sampled, worst error {errs.max():.3%}, {bad} over {tol:.1%}",
                  worst=float(errs.max()))


def check_known_points(points: list[dict], node_xy: np.ndarray, epsg: int, tol_m: float) -> dict:
    if not points:
        return result("known points", "skipped", "no [[known_point]] entries in config/validate.toml")
    if not len(node_xy):
        return result("known points", "fail", "no road nodes")
    far = []
    for p in points:
        e, n = crs.lonlat_to_utm(p["lon"], p["lat"], epsg)
        d = float(np.hypot(node_xy[:, 0] - e, node_xy[:, 1] - n).min())
        if d > tol_m:
            far.append(f"{p['name']} {d:.1f} m")
    return result("known points", "fail" if far else "pass",
                  f"{len(points)} points; " + ("too far: " + ", ".join(far) if far else f"all within {tol_m} m"))


def components(n_nodes: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Component label per node of an undirected graph given as edge endpoint index arrays."""
    parent = np.arange(n_nodes)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for u, v in zip(a.tolist(), b.tolist()):
        ru, rv = find(u), find(v)
        if ru != rv:
            parent[ru] = rv
    return np.array([find(i) for i in range(n_nodes)])


def check_connected(name: str, from_ids: np.ndarray, to_ids: np.ndarray, min_share: float) -> dict:
    """The largest component must hold min_share of the nodes; the rest are reported as islands."""
    nodes, inv = np.unique(np.concatenate([from_ids, to_ids]), return_inverse=True)
    if not len(nodes):
        return result(name, "fail", "empty graph")
    lab = components(len(nodes), inv[:len(from_ids)], inv[len(from_ids):])
    sizes = Counter(lab.tolist())
    main = max(sizes.values())
    islands = len(sizes) - 1
    share = main / len(nodes)
    return result(name, "pass" if share >= min_share else "fail",
                  f"{share:.1%} of {len(nodes):,} nodes in the largest component; {islands:,} islands "
                  f"holding {len(nodes) - main:,} nodes", main_share=share, islands=islands)


def inferred_shares(signal_src: list[str], ped_src: list[str], ped_length: list[float],
                    lane_src: list[str]) -> dict:
    """Overall share of guessed signals, generated walkway length and default lane counts (reported, never fails).

    Wards are not staged, so this is region-wide; the per-cell reports of s03, s04 and s05 break it down.
    """
    sig = sum(s == "inferred" for s in signal_src) / max(len(signal_src), 1)
    ped = sum(l for s, l in zip(ped_src, ped_length) if s == "generated") / max(sum(ped_length), 1e-9)
    lane = sum(s == "default" for s in lane_src) / max(len(lane_src), 1)
    return result("inferred shares", "pass",
                  f"signals {sig:.0%} inferred, walkway length {ped:.0%} generated, lane counts {lane:.0%} default",
                  signals=sig, sidewalks=ped, lanes=lane)


def check_transit(patterns: list[dict], min_ok_share: float) -> dict:
    """Share of route patterns whose shape matched the road network well (from s08)."""
    name = "GTFS shapes matched to roads"
    if not patterns:
        return result(name, "skipped", "no s08_transit output")
    ok = sum(p["quality"] == "ok" for p in patterns) / len(patterns)
    return result(name, "pass" if ok >= min_ok_share else "fail",
                  f"{ok:.1%} of {len(patterns):,} route patterns matched well (needs {min_ok_share:.0%})")


INPUTS = ["roads/links.parquet", "roads/nodes.parquet", "peds/ped_edges.parquet", "control/signals.parquet"]
OPTIONAL_INPUTS = ["transit/patterns.parquet"]       # read when s08 has run


def input_stamps(base: Path) -> dict[str, int]:
    """Modification time of every file a validation run read, so a later bake can tell the report is stale."""
    return {p: (base / p).stat().st_mtime_ns for p in INPUTS + OPTIONAL_INPUTS if (base / p).exists()}


def stale_inputs(base: Path, stamps: dict[str, int]) -> list[str]:
    return [p for p, t in stamps.items() if not (base / p).exists() or (base / p).stat().st_mtime_ns != t]


def overall(checks: list[dict]) -> str:
    return "fail" if any(c["status"] == "fail" for c in checks) else "pass"
