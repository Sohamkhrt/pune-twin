# P2 slice 1: vehicles on the pilot network (design)

Status: draft for review. Decisions the user made: Rust engine as a separate local process, state sent to the viewer
over a WebSocket on 127.0.0.1, first slice = cars on the pilot area.

## Goal

A Rust program (`sim/`) loads the baked pilot network, runs private cars on it in real time or faster, obeys
signals and turn bans, and streams vehicle positions to the viewer, which draws them as instanced boxes. The point of
the slice is to prove the loop (bake -> engine -> binary stream -> instanced render) and the speed budget, not to be
realistic yet.

## Non-goals (later slices)

Buses and trains on timetables, pedestrians, two-wheelers and lateral filtering, mesoscopic tier, micro/meso handover,
calibration, scenarios and the event log, multi-day runs, analysis exports.

## Anti-goals

No claim of calibration: every parameter is a labelled default. No silent teleporting of vehicles to make flow look
good. No engine state the viewer cannot inspect.

## Inputs (already baked)

`data/<area>/bake/road_graph.bin`: directed CSR, per edge `g_len` (m), `g_speed` (km/h), `g_lanes`, `g_link` (link id),
turn bans as pairs of CSR edge indices. `manifest.json` gives the origin.

## What the bake does not give the engine yet (needed before coding)

1. **Link geometry for placing vehicles.** The viewer needs x, y per vehicle. Either the engine sends (edge, offset)
   and the viewer places it on the polyline it already has, or the engine loads polylines. Decision: send
   (edge index, offset m, lane) and let the viewer place it. The engine then never needs geometry.
   The viewer needs a map from CSR edge index to the chunk and road it lives in: bake `link_id` to chunk
   ids in the manifest, or load `rd_id` from the chunks (already there).
2. **Signals.** `control/signals.parquet` and `signal_phases.parquet` exist but are not in the bake. Add a
   `signals.bin` with, per signalised junction: cycle time, offsets, and which incoming edge is green in which
   phase (from `signal_phases`), plus a flag for inferred timings (45% on the pilot).
3. **Junction connections.** Turn restrictions are bans only. A vehicle needs the allowed (in-edge, out-edge) pairs
   at a node, which the CSR gives (every out edge of the node, minus bans). No curves: vehicles hop from edge end to
   edge start. Acceptable for slice 1.
4. **Demand.** None exists. Slice 1 uses a synthetic origin-destination set: random pairs of nodes that are
   connected in the main component, weighted by building counts near each node (s06 gives buildings with drive
   access). Documented as synthetic.

## Engine design

- Fixed step 0.5 s. Single thread first, structure-of-arrays vehicle state (edge, offset, speed, lane, route cursor),
  so a later rayon or per-region split is mechanical.
- Car following: Intelligent Driver Model with per-vehicle parameters drawn from a seeded distribution. Lane change:
  none in slice 1 (one queue per edge direction, lanes only scale capacity at the stop line). Documented limit.
- Junctions: a vehicle may enter the next edge if there is space at its start (gap >= minimum headway) and the signal
  is green or the node is unsignalised (priority by FIFO arrival, no conflict model yet).
- Routing: A* on `g_len / speed` over the CSR, honouring turn bans through edge-pair state. Routes computed at spawn,
  cached by (origin, destination).
- Determinism: one seeded RNG, fixed step, no wall-clock reads in the model. The same seed gives the same run;
  tested with a hash of the state after N steps.

## Protocol (engine -> viewer)

Binary frames over `ws://127.0.0.1:<port>`, little endian, one frame per 0.1 s of wall time:

    u32 magic "PTSF"  u32 version  f64 sim_time_s  u32 n_vehicles
    then per vehicle: u32 id, u32 edge, f32 offset_m, f32 speed_mps, u8 lane, u8 kind, u16 pad

Full state each frame in slice 1 (24 bytes x 5,000 vehicles = 120 kB; fine on localhost). Diffs come when counts grow.
Viewer to engine: JSON text messages `{"cmd": "pause" | "play" | "speed", ...}`. The server accepts only localhost
connections and only these commands; anything else is dropped.

## Viewer changes

A `Vehicles` module: one `InstancedMesh` of a box per kind, matrices rebuilt per frame from the latest frame,
placed using the road polylines of the loaded R0 chunks (edge -> polyline lookup by `link_id`). Vehicles on links
whose chunk is not loaded at R0 are drawn at the coarse position or skipped (decision: skipped, counted in the HUD).
Click on a vehicle shows id, speed, route progress.

## Budgets

Engine: 5,000 vehicles on the pilot at >= 20x real time on this laptop CPU, measured by a test. Viewer: frame time
unchanged at 5,000 instances. Both are asserted by tests, not eyeballed.

## Tests

- IDM unit tests: free road reaches the speed limit, follower never overlaps the leader, stops behind a stopped car.
- Signal tests: no vehicle crosses a stop line on red in 1,000 steps.
- Turn ban test: a route never uses a banned pair.
- Conservation test: vehicles spawned = vehicles on network + finished.
- Determinism test (hash).
- Protocol round trip (Rust writes, TypeScript reads) with a shared fixture file.

## Open questions for the user

1. Whether the synthetic demand is acceptable for slice 1 (real counts do not exist in the data).
2. Whether signal timing for inferred signals should be shown to the viewer as red (they are guessed) in the first
   viewer pass.

## Prerequisite on this machine

Rust 1.100 is installed, but linking needs the MSVC C++ build tools (`link.exe`), which are not installed. Without
them nothing compiles. See the plan for the options.
