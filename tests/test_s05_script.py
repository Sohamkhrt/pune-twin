"""s05 CLI behaviour, coverage report and the pilot budget."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "pipeline"))
from pune_twin import config, peds  # noqa: E402
from scripts import s05_peds  # noqa: E402

PILOT_READY = all((config.area_dir("pilot") / p).exists() for p in
                  ["roads/kerbs.parquet", "control/signals.parquet", "stage/peds.parquet"])


def test_report_needs_step_4():
    with pytest.raises(SystemExit) as e:
        s05_peds.main(["--step", "3", "--report"])
    assert e.value.code == 2


def test_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s05_peds.main(["--area", "pilot"])
    assert "s03_roads" in str(e.value) and "s04_control" in str(e.value)


def test_report_with_no_generated_edges_does_not_crash():
    g = peds.build_mapped([{"osm_id": 1, "tags": {"highway": "footway"},
                            "coords": [(400000.0, 2000000.0), (400100.0, 2000000.0)]}])
    cells = s05_peds.coverage(g, peds.connect(g))
    assert len(cells) == 1 and cells[0]["share_generated"] == 0.0 and cells[0]["dead_ends"] == 2


def test_coverage_of_empty_graph_is_empty():
    assert s05_peds.coverage(peds.Graph(), peds.connect(peds.Graph())) == []


@pytest.mark.slow
@pytest.mark.skipif(not PILOT_READY, reason="needs pilot stage, roads and control outputs")
def test_s05_pilot_under_budget_and_lower_step_drops_report():
    out = config.area_dir("pilot") / "peds"
    t0 = time.time()
    r = subprocess.run([sys.executable, "-m", "scripts.s05_peds", "--area", "pilot", "--report"],
                       cwd=REPO / "pipeline", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert time.time() - t0 < 90 and (out / "report.csv").exists()
    r = subprocess.run([sys.executable, "-m", "scripts.s05_peds", "--area", "pilot", "--step", "1"],
                       cwd=REPO / "pipeline", capture_output=True, text=True)
    assert r.returncode == 0 and not (out / "report.csv").exists()
    r = subprocess.run([sys.executable, "-m", "scripts.s05_peds", "--area", "pilot"],   # leave the full graph behind
                       cwd=REPO / "pipeline", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
