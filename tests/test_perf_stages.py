"""Pilot time budgets for stages 06 to 11 (each phase gets a perf budget test). Skipped without pilot data."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipeline"))
from pune_twin import config  # noqa: E402

BASE = config.area_dir("pilot")
NEEDS = ["roads/links.parquet", "control/signals.parquet", "peds/ped_edges.parquet", "stage/buildings.parquet"]
BUDGETS = [("s06_buildings", 30), ("s07_terrain", 40), ("s08_transit", 60), ("s09_layers", 20),
           ("s11_validate", 20), ("s10_bake", 30)]      # s11 before s10: the bake refuses a stale report


@pytest.mark.slow
@pytest.mark.skipif(not all((BASE / p).exists() for p in NEEDS) or not (config.RAW_DIR / "gtfs" / "pmpml_gtfs.zip").exists(),
                    reason="needs the pilot outputs of s01 to s05 and the GTFS feed")
@pytest.mark.parametrize("script,budget_s", BUDGETS)
def test_stage_under_budget(script, budget_s):
    t0 = time.time()
    r = subprocess.run([sys.executable, "-m", f"scripts.{script}", "--area", "pilot"], cwd=REPO / "pipeline",
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:] + r.stdout[-500:]
    assert time.time() - t0 < budget_s
