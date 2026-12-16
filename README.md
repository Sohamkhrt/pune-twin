# Pune twin

A 1:1 metric digital twin and open-ended transit sandbox of the Pune Metropolitan Region
(PMC + PCMC + Hinjawadi + cantonments). One scene unit is one metre in UTM zone 43N (EPSG:32643).

Plan: see the project's implementation plan doc. This repo follows its phases:

| Phase | What | Status |
| --- | --- | --- |
| P1 | Data pipeline, 500 m chunks, full-region renderer | In progress: CRS, fetch, OSM staging |
| P2 | GTFS playback, micro + meso mixed traffic, transit ops | Not started |
| P3 | Multi-hop commuter AI | Not started |
| P4 | 3D sandbox editor | Not started |
| P5 | Finance, timeline, environment | Not started |
| P6 | Calibration, advisor, reports | Not started |

## Layout

```
config/region.toml      region bbox, project origin, chunk size, data URLs
pipeline/pune_twin/     shared library (config, crs, geoparquet)
pipeline/scripts/       numbered pipeline stages (sNN_*.py)
tests/                  pytest
data/                   downloads and outputs (git-ignored)
```

## Coordinates

* Stored geometry: EPSG:32643 grid metres.
* Scene: UTM minus the project origin (E 350000, N 2020000); X east, Y up, Z = -north.
* Grid lengths in Pune are ~0.022 % shorter than ground lengths (scale factor ~0.99978).
  `crs.ground_length()` converts link lengths for the simulation.
* Chunks are 500 m squares aligned to the UTM grid: `crs.chunk_key(e, n)`.

## Setup (Windows, macOS or Linux)

Windows PowerShell (run one line at a time; PowerShell 5 has no `&&`):

```
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m pytest -q
```

If activation says scripts are disabled, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.
On macOS or Linux, activate with `source .venv/bin/activate`.

## Run the pipeline so far

```
cd pipeline
python -m scripts.s00_fetch          # OSM western-zone extract (~1-2 GB) + Copernicus DEM
python -m scripts.s01_stage          # clip to region, reproject, write data/<area>/stage/*.parquet
```

Put the PMPML GTFS zip at `data/raw/gtfs/pmpml.zip`; the fetch stage records it in the manifest.

The first `s01_stage` run reads every tagged object in the western-zone file, so expect
it to take a while (tens of minutes). Later stages only read the staged Parquet.
