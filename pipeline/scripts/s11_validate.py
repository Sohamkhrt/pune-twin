"""Stage 11: validation checks on the staged data, with a report. A failing check stops s10_bake.

    python -m scripts.s11_validate --area pilot

Checks: sampled road lengths against geodesic measurements, known points, road and walkway graph
connectivity, and the shares of guessed signals, sidewalks and lane counts. GTFS stops and shapes are
skipped until s08_transit has run. Thresholds: config/validate.toml.

Needs data/<area> from s03 (step 5), s04 and s05. Exit code 1 when a check fails.

Output (data/<area>/validate/):  report.json  report.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from shapely import wkb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config  # noqa: E402
from pune_twin import validate as v  # noqa: E402
from pune_twin.config import AREAS, load  # noqa: E402


def run_checks(base: Path, epsg: int, d: dict) -> list[dict]:
    all_links = pq.read_table(base / "roads" / "links.parquet",
                              columns=["from_node", "to_node", "length_ground_m", "src_lanes", "internal",
                                       "geometry"]).to_pylist()
    links = [r for r in all_links if not r["internal"]]            # internal links join the arms of a chowk
    polylines = [np.asarray(wkb.loads(r["geometry"]).coords) for r in links]
    from_ids = np.array([r["from_node"] for r in all_links], np.int64)
    to_ids = np.array([r["to_node"] for r in all_links], np.int64)
    nodes = pq.read_table(base / "roads" / "nodes.parquet", columns=["geometry"]).to_pylist()
    node_xy = np.array([wkb.loads(r["geometry"]).coords[0] for r in nodes]) if nodes else np.zeros((0, 2))
    pe = pq.read_table(base / "peds" / "ped_edges.parquet", columns=["from_node", "to_node", "src", "length_ground_m"])
    sig = pq.read_table(base / "control" / "signals.parquet", columns=["src"]).column(0).to_pylist()
    return [
        v.check_lengths([r["length_ground_m"] for r in links], polylines, epsg, d["length_sample"],
                        d["length_tolerance"], d["seed"]),
        v.check_known_points(d.get("known_point", []), node_xy, epsg, d["position_tolerance_m"]),
        v.check_transit(pq.read_table(base / "transit" / "patterns.parquet", columns=["quality"]).to_pylist()
                        if (base / "transit" / "patterns.parquet").exists() else [], d["transit_ok_share"]),
        v.check_connected("road graph connected", from_ids, to_ids, d["main_component_min"]),
        v.check_connected("walkway graph connected", np.array(pe.column("from_node").to_pylist(), np.int64),
                          np.array(pe.column("to_node").to_pylist(), np.int64), d["main_component_min"]),
        v.inferred_shares(sig, pe.column("src").to_pylist(), pe.column("length_ground_m").to_pylist(),
                          [r["src_lanes"] for r in links]),
    ]


def write_report(out: Path, checks: list[dict], status: str, stamps: dict[str, int] | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps({"status": status, "checks": checks, "inputs": stamps or {}}, indent=1),
                                     encoding="utf-8")
    lines = [f"# Validation: {status.upper()}", ""] + [f"- **{c['status']}**: {c['name']}: {c['detail']}" for c in checks]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    args = ap.parse_args(argv)
    cfg = load()
    base = config.area_dir(args.area)
    missing = [p for p in v.INPUTS if not (base / p).exists()]
    if missing:
        sys.exit(f"{base} incomplete, missing {', '.join(missing)}. Run s03_roads (step 5), s04_control and s05_peds "
                 f"with --area {args.area}")
    t0 = time.time()
    checks = run_checks(base, cfg.epsg, v.load_defaults())
    status = v.overall(checks)
    write_report(base / "validate", checks, status, v.input_stamps(base))
    for c in checks:
        print(f"{c['status']:7s} {c['name']}: {c['detail']}")
    print(f"Validation {status} in {time.time() - t0:,.1f} s -> {base / 'validate' / 'report.md'}")
    if status == "fail":
        sys.exit(1)


if __name__ == "__main__":
    main()
