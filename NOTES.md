# NOTES

Running log of decisions and state, so a fresh session can resume without re-reading the repo.
Newest entries at the bottom of each section.

## Constraints

- Target: Windows laptop, 8 GB VRAM, 16 GB RAM, PowerShell 5 (no `&&` chaining).
- 1:1 world, EPSG:32643, 1 unit = 1 m. Scene = UTM minus origin (E 350000, N 2020000); X east, Y up, Z = -north.
- 60 fps at 100k instanced agents. 500 m tiles + LODs (R0..R3 = 500/1000/2000/4000 m), frustum culling, GPU instancing.
- Sim runs in a separate process and sends binary state diffs.
- Local servers bind to 127.0.0.1 only. Validate every user-loaded file (GTFS, scenarios). No secrets in git.
- Each phase gets a perf budget test.

## Workflow

brainstorming -> writing-plans -> executing-plans, one phase at a time. TDD for pipeline and sim.
Before commit: /code-review and /simplify. Before merge: /security-review.

## State

- 2026-12-10: P1 in progress. Done (commit 0508919): `config/region.toml`, `pune_twin/{config,crs,geoparquet}.py`,
  `s00_fetch` (Geofabrik western-zone PBF + Copernicus GLO-30 DEM), `s01_stage` (OSM -> data/stage/*.parquet:
  roads, peds, buildings, control, rail, landuse; osm_id + tags JSON + WKB in grid metres), 7 tests.
- 2026-12-10: Plan = `Pune 1 1 transit sandbox implementation plan.pdf` (repo root, untracked). Same content as the
  Claude Docs doc https://claude.ai/artifact/E4MgGuMaGpeDwpHZZL3bSg (tab 1 plan, tab 2 mechanics map of 104 mechanics).
- 2026-12-10: Repo `s01_stage` covers plan scripts 01_clip + 02_stage in one pass (pyosmium + pyproj, not osmium CLI
  + DuckDB). Next plan script: 03_roads.
- 2026-12-10: `.venv` is Python 3.15.2. `pip install -e ".[dev]"` needed `[tool.setuptools.packages.find] where =
  ["pipeline"]` (flat-layout discovery failed on `config` + `pipeline`). Baseline: 7 tests pass.
  No `data/` yet: s00/s01 never run on this machine.

- 2026-12-10: s03_roads design: docs/superpowers/specs/2026-12-10-s03-roads-design.md (approved).
  User wants every step run on the pilot area and shown as a browser map page before moving on.

- 2026-12-10: s03_roads steps 1-5 built and user-checked on the pilot (branch s03-roads).
  Region budget (first run, this laptop): s01_stage --area region 172 s; s03_roads --area region
  --step 5 --report 222-380 s (varies run to run), peak RAM 1.91 GB (launcher + worker process).
  Region: 107,148 staged roads -> 400,510 links, 57,177 junction shapes, 176 turn bans.
  RAM must be measured on the whole process tree: .venv python.exe on Windows is a launcher.

## Next (resume here)

1. Branch `s03-roads` is NOT merged. Before merging: run /code-review, /simplify, /security-review,
   then merge to main (user approval needed).
2. Deferred minors from final review (ledger: .superpowers/sdd/2026-12-10-s03-roads/progress.md, gitignored):
   silent lanes/width parse failures; uneven lane split past kerb; kerb side reference on oneway=-1;
   single-connection ring gets no lanes; stale later-step parquet after lower --step rerun;
   missing restrictions.parquet crash; fixed preview port 8765; OSM value "constructor" breaks preview colours.
3. Then next P1 plan script: 04_control (signals, crossings, speed breakers onto links).
4. Preview: `cd pipeline; ..\.venv\Scripts\python -m scripts.preview --area pilot` (127.0.0.1:8765).

## Decisions

- Pilot area (user's choice): Shivajinagar, FC Road, Ganeshkhind, Aundh, Baner. bbox lon 73.765-73.862, lat 18.505-18.572.
- Step check = single-file HTML map page (MapLibre, OSM + satellite base), user inspects, then commit.

- Pipeline: Python 3.11+, pyosmium, shapely 2, pyarrow GeoParquet, duckdb, rasterio.
- Chunks: 500 m squares aligned to the UTM grid, key = `crs.chunk_key(e, n)`.
- Sim link lengths use `crs.ground_length()` (grid scale factor ~0.99978 in Pune).

- Stack (from plan): Rust sim engine (SoA, rayon, PyO3), Three.js WebGPU viewer (WebGL2 fallback), PMTiles for 2D,
  SQLite scenario event log, Python/Polars analysis. Sim 10 Hz, viewer interpolates to 60 fps, ~10 B/agent diffs,
  zstd, local WebSocket.
- P1 scope: scripts 00-11, R0-R3 render tiers, worker loader + LRU cache, free-fly + street camera, metre ruler,
  provenance view (mapped vs inferred).
- P1 gate: 60 fps street level, >=30 fps region fly-over, VRAM < 3.5 GB, all 11_validate checks pass.

## Open questions

- Project origin: repo N 2030000, plan example says N 2020000. Repo value kept unless user says otherwise.
- From plan: GTFS has shapes.txt? Any observed data? Browser vs desktop (plan assumes browser)? Priority corridors?
- Exact region polygon (`config/region.geojson`) still to draw; bbox used for now.

## 2026-12-11 resume point

- s03-roads: code-review fixes committed (d8e000e), 129 tests pass, pilot re-staged (s01) and rerun.
  Still TODO before merge into local main (user approved local merge, no push): /simplify, /security-review.
- s04-control branch (stacked on s03-roads): 04_control built, spec
  `docs/superpowers/specs/2026-12-11-s04-control-design.md`. Pilot: 3,135 control nodes -> 1,119 link
  controls, 4 unattached; 78 mapped + 74 inferred signalised junctions; 164 controllers, 361 phases.
  Previews 11-14 in data/pilot/preview. Not yet reviewed (/code-review, /simplify, /security-review).
- Origin switch approved: set origin_northing = 2020000.0 in config/region.toml (+ README, NOTES,
  extent test). Not done. Stored data is UTM, so no regeneration.
- User approvals in effect: commit freely, self-approve designs, local merge only, no git push.
- Flake seen once: test_s03_pilot_under_budget failed while the review agent was running; passes since.

## 2026-12-16 resume point

- s03-roads + s04-control reviewed (/simplify, /code-review, /security-review clean) and merged into local main (no push). Origin northing now 2020000. 129 tests pass.
- Pilot s04 after review fix: 74 mapped + 75 inferred signalised junctions, 168 controllers, 368 phases.
- Next P1 plan script: 05 (see plan PDF). Skipped simplify items (shared report/CLI helpers, CLink vs Link, [control] config) are candidates for a later cleanup pass.

## 2026-12-16 s05_peds (branch s05-peds, not merged)

- Design `docs/superpowers/specs/2026-12-16-s05-peds-design.md`, plan `docs/superpowers/plans/2026-12-16-s05-peds.md`. `config/ped_defaults.toml` widths are unverified starting estimates.
- Pilot: 983 mapped ways -> 1,454 edges; 21,665 generated sidewalks; 9 crossing joins + 276 generated crossings; 20,274 components joined, 629 stranded, 10,546 dead ends. Runs in ~20-30 s.
- Known weakness: step 4 welds nodes of different components within 25 m with `connector` edges, which can bridge a road where no crossing exists. 10.5k dead ends mostly at generated-sidewalk ends near junction mouths. Both need a look at the preview before trusting the graph.
- TODO before merge: /simplify, /code-review, /security-review.

- 2026-12-16 s05 after review: welds stay on one layer and refuse to cross road kerbs (pilot 814 stranded, 11,683 dead ends). /simplify applied (shared union-find, Graph.node_layers, attrs.parse_layer/parse_width). Skipped, candidates for later: vectorise _Targets.nearest/_insert/build_mapped snapping and generate_sidewalks (efficiency review), shared report/preview helpers across s03-s05, Enum for edge kind/src, PedParams config, noding module, move coverage into peds.py.

## 2026-12-17 pipeline finished on the pilot (local main, nothing pushed)

- Built s06_buildings, s07_terrain, s09_layers, s10_bake, s11_validate (specs in script docstrings; defaults in config/{building_defaults,terrain,layer_defaults,validate}.toml, all unverified estimates). 08_transit NOT built: needs a PMPML GTFS feed in data/raw/gtfs. PMTiles NOT written: needs an MVT encoder (tippecanoe or a Python one).
- Run order per area: s00 s01 s03(step 5) s04(step 3) s05 s06 s07 s09 s11 s10. s10 refuses to bake when s11 failed (--force overrides); a missing report only warns.
- s11 found a real s05 bug: node keys one rounding step apart stayed separate nodes, so the walkway graph had 21k islands. Fixed (node_at merges neighbours, edge crossings are noded, connect attaches each component to the nearest foreign edge). Pilot walkway graph now 98.3% in one component, road graph 98.5%.
- A connector that crosses a road kerb is a kind=crossing edge (src=connector); check the previews before trusting these.
- Chunk format: pune_twin/bake.py (header, section table, 8-byte aligned arrays). Ids are i64; ground NaN means no DEM data; every chunk over the DEM gets a ground grid. Turn bans index CSR edge positions.
- Review leftovers: s11 gate does not detect stale reports; hand-placed known points still to be surveyed (config/validate.toml); simplify not run on s06-s11; earlier-skipped vectorisation items remain.

- 2026-12-17: full region run done (s03 s04 s05 s06 s07 s09 s11 s10, all pass; bake R0 10,903 chunks 197 MB, graphs 10.5 + 30.2 MB). Remaining: 08_transit (needs GTFS), PMTiles, /simplify on s06-s11, hand-surveyed known points, perf budget tests for s06-s11, previews not eyeballed.

- 2026-12-17 /simplify on s06-s11 applied: config.load_toml, geoparquet.write_rows, s11 real transit check (data/<area>/transit patterns, threshold transit_ok_share). Deferred: shared links reader (read_links) and from_wkb/numpy bulk decoding in s06/s07/s10/s11 (about 20-60 s each on region, scipy would help: not installed); snap_nearest into a spatial module; moving s10 LOD policy and graph builders into bake.py; area_polygon out of s03_roads; check registry in validate.py; shared stage-tag reader.
- 2026-12-17 PMTiles done: pune_twin/tiles.py (own MVT encoder, because mapbox-vector-tile needs a C compiler for pyclipper) + s10 writes bake/overview.pmtiles (zoom 8-14: roads by class, metro lines/stations, bus stops). Lines and points only; no buildings or polygons yet. Not viewed in a map; only the spec example and a read-back are tested.

- 2026-12-17 P1 viewer slice 1 in viewer/ (Vite + TypeScript + Three.js, WebGL2): chunk reader, quadtree LOD over R0-R3 with hysteresis, worker decoding, LRU byte budget, terrain with skirts, roads, walkways, extruded buildings, control points, free-fly and street cameras, ruler, provenance colours (s10 now bakes rd_src, bd_src, pd_src). 19 vitest tests. Checked by headless screenshots on the pilot only, software rendering (no GPU numbers yet). Not done: R3 height-field-only buildings are drawn as ground bumps, no WebGPU, no 60 fps measurement on a real GPU, no region run in the viewer, no instanced trees/street lights, no click-to-inspect provenance details.
- 2026-12-17 viewer on the full region bake (BAKE_DIR=../data/region/bake): loads, 195 R3 roots, 10-12 MB resident in typical views. Headless Edge on the Intel iGPU (GPU=1 node tools/shot.mjs) shows 120 fps in light views (8 R0 chunks); not a stress test, dense-city and 100k-instance load still unmeasured.
- 2026-12-17 viewer slice 2: click-to-inspect (feature ids per vertex, attrs copied per chunk), inferred street lights (s10 bakes rd_lit from s09 lighting; LAMPS_PER_100M_FULL = 4 is an estimate), LOD distance now includes camera height, HUD shows draw calls and triangles. Dense views on the Intel iGPU: 120 fps, at most 0.12M triangles and 55 draw calls. No tree data exists (OSM natural=tree not staged), so no trees. R3 buildings stay a height field in the ground mesh, as the plan says. Junction and road-edge cleanup not done.
- 2026-12-17 P2 slice 1 built: sim/ (Rust 1.100, MSVC Build Tools installed via winget) reads road_graph.bin and the new signals.bin (s10), IDM cars, fixed-time signals, turn bans, synthetic uniform trips; WebSocket to the viewer (vehicles.ts, ?engine=ws://127.0.0.1:8788). 17 cargo tests (no overlap, conservation, no red-light crossing, ban-respecting routes, determinism hash, speed budget). Pilot: 5000 vehicles at ~157x real time, 2000 at ~286x. Viewer shows vehicles only on links in loaded R0 chunks. Not done: lanes and lane changes, junction conflicts, buses on transit.bin, pedestrians, meso tier, real demand, vehicle click-inspect, region run. Port 8787 was taken on this machine, use 8788.
