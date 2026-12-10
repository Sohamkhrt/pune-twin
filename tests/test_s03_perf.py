"""s03 coverage report and the pilot performance budget."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import config  # noqa: E402
from pune_twin.roads.attrs import assign, load_defaults  # noqa: E402
from pune_twin.roads.model import RoadWay  # noqa: E402
from pune_twin.roads.report import coverage  # noqa: E402
from pune_twin.roads.topology import build_links  # noqa: E402

X0, Y0 = 400000.0, 2000000.0
REPO = Path(__file__).resolve().parents[1]


def _net():
    ways = [RoadWay(1, [1, 2], [(X0, Y0), (X0 + 100, Y0)], {"highway": "primary", "lanes": "4"}),
            RoadWay(2, [3, 4], [(X0, Y0 + 50), (X0 + 100, Y0 + 50)], {"highway": "residential"}),
            RoadWay(3, [5, 6], [(X0, Y0 + 90), (X0 + 100, Y0 + 90)], {"highway": "service"})]
    links, _ = build_links(ways, box(X0 - 1e4, Y0 - 1e4, X0 + 1e4, Y0 + 1e4))
    by = {w.way_id: w for w in ways}
    d = load_defaults()
    return links, [assign(l, by[l.way_id], d) for l in links]


def test_coverage_excludes_minor_links():
    links, a = _net()
    cells = coverage(links, a, cell_m=2000)
    assert sum(c["links"] for c in cells) == 4   # 2 primary + 2 residential links, no service


def test_coverage_shares_between_0_and_1():
    links, a = _net()
    (c,) = coverage(links, a, cell_m=2000)
    assert c["default_lanes"] == pytest.approx(0.5)   # residential defaulted, primary tagged
    for k in ("default_lanes", "default_speed", "default_width"):
        assert 0.0 <= c[k] <= 1.0


@pytest.mark.slow
@pytest.mark.skipif(not (config.area_dir("pilot") / "stage" / "roads.parquet").exists(),
                    reason="needs data/pilot/stage (run s01_stage --area pilot)")
def test_s03_pilot_under_budget():
    psutil = pytest.importorskip("psutil")
    t0 = time.time()
    p = subprocess.Popen([sys.executable, "-m", "scripts.s03_roads", "--area", "pilot", "--step", "5"],
                         cwd=REPO / "pipeline", stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    proc, peak = psutil.Process(p.pid), 0
    while p.poll() is None:
        try:
            # the venv python.exe on Windows is a launcher: count the real interpreter (its child) too
            tree = [proc, *proc.children(recursive=True)]
            peak = max(peak, sum(q.memory_info().rss for q in tree))
        except psutil.NoSuchProcess:
            break
        time.sleep(0.1)
    elapsed = time.time() - t0
    assert p.returncode == 0, p.stderr.read().decode(errors="replace")[-2000:]
    assert peak > 100 * 1024 ** 2, "memory was not measured"
    assert elapsed < 60, f"{elapsed:.1f} s"
    assert peak < 2 * 1024 ** 3, f"peak RSS {peak / 1e9:.2f} GB"
