# s05_peds: pedestrian graph

Date: 2026-12-16. Phase: P1. Plan reference: pipeline script `05_peds` in
`Pune 1 1 transit sandbox implementation plan.pdf`:

> Build the pedestrian graph: OSM footways, sidewalks, crossings, footbridges, subways, steps
> and elevators. Generate a sidewalk along each road by class where none is mapped. Join
> everything into one connected graph and flag dead ends.

Design approved by Claude under the user's standing approval (self-approve designs, show the
pilot map page after each step, local commits only, no push).

## Goals

- One walkable graph for the pilot area that agents can route over: nodes and edges in grid
  metres, every edge tagged mapped / generated / connector so the provenance view can show it.
- Real OSM walking infrastructure kept as mapped. Gaps filled by generated sidewalks and
  crossings, labelled as inferred.
- Honest connectivity: components and dead ends are reported, never hidden.

Non-goals: pedestrian demand or behaviour, indoor routing, stair/lift capacity, bus stop
access (s08), accessibility scoring beyond a `step_free` flag.
Anti-goal: a graph that looks connected because gaps were bridged with long invented edges.
Connector edges are short, capped, and counted in the report.

## Inputs

- `data/<area>/stage/peds.parquet` (s01): footway, path, steps, cycleway, pedestrian, corridor
  ways. Tags JSON, LineString in grid metres, `node_ids` not kept, so shared vertices are
  matched by coordinates (1 mm snap).
- `data/<area>/stage/roads.parquet` (s01): `sidewalk*` tags per road way.
- `data/<area>/roads/{links,kerbs,junctions}.parquet` (s03): kerb lines give the road edge to
  offset sidewalks from. s05 never rebuilds the road network.
- `data/<area>/control/controls.parquet` (s04): crossing and signal positions.

## Output (`data/<area>/peds/`)

- `ped_nodes.parquet`: `node_id`, `component`, `degree`, `dead_end`, Point.
- `ped_edges.parquet`: `edge_id`, `from_node`, `to_node`, `kind` (`footway`, `sidewalk`,
  `crossing`, `steps`, `bridge`, `subway`, `elevator`, `path`), `src` (`mapped`, `generated`,
  `connector`), `osm_id` (null if generated), `road_link_id` (the road a sidewalk or crossing
  runs along or across, else null), `layer`, `width_m`, `length_ground_m`, `step_free`,
  `signalised` (crossings), LineString.
- `report.csv` + `report.parquet`: per 2 km cell, graph km by `src`, components, dead ends.

## Steps (each step writes its output and a preview page, as in s03 and s04)

1. **Mapped graph.** Classify each staged way into a `kind`: `footway=sidewalk` to sidewalk,
   `footway=crossing` or `crossing=*` to crossing, `highway=steps` to steps,
   `bridge=yes` to bridge, `tunnel=yes` to subway, `conveying=*` to elevator, the rest by
   `highway`. Noding: split ways at shared vertices and at other ways' endpoints that lie
   within 0.3 m of the line, but only between ways on the same `layer`, so a footbridge never
   joins the road under it. Bridge and subway ends join at their endpoints only.
2. **Generated sidewalks.** For each road link side without a mapped sidewalk (no mapped ped
   edge within 6 m of the kerb line), offset the s03 kerb line by a class width from
   `config/ped_defaults.toml` (width and on/off per highway class; none on motorway, trunk
   without sidewalk tag, service and track; `sidewalk=no` or `sidewalk:<side>=no` is honoured).
   Trim at junctions so the two sidewalks at a corner meet at one node.
3. **Crossings and joins.** Snap each mapped crossing end to the nearest sidewalk or
   footway within 12 m (connector edge if not touching). Generate a crossing across each arm
   of a signalised junction (s04 `signals.parquet`) that has no mapped crossing within 20 m,
   joining the two sidewalk corner nodes. Those are `src=generated`, `signalised=true`.
4. **Connectivity.** Label components. Join each non-main component to the nearest main
   component node within 25 m by a `connector` edge. Flag as `dead_end` any degree-1 node
   that is not a mapped way end on a building, landuse or road side (a heuristic: a true
   cul-de-sac footway end is kept flagged, and the report counts them). Components still
   disconnected after joining are listed in the report with size and location.

`--step 1..4`, `--preview`, `--report`, `--no-open`, `--area` as in s04. Re-running at a
lower step deletes later-step outputs. `--report` needs step 4.

## Approaches considered

- **A. Sidewalks as offsets of s03 kerbs (chosen).** Reuses an existing, already verified
  road-edge geometry and junction trimming. Cost: depends on s03 kerb quality.
- B. Offset raw OSM road centrelines in s05. Duplicates s03's lane and width logic, drifts
  from where cars actually drive. Rejected.
- C. Skip generated sidewalks and rely on mapped ones only. Pilot has 291 mapped sidewalk
  ways against about 13,000 roads, so the graph would be mostly disconnected. Rejected.
- Noding with DuckDB spatial SQL vs shapely: shapely + STRtree, matching s03 and s04. DuckDB
  is not otherwise used in the repo.

## Constraints

- 1 unit = 1 m grid; edge lengths use `crs.ground_length()`.
- Perf budget test on the pilot, like s03 and s04.
- Validate that staged files exist; exit with the command to run if not.
- Pilot facts (staged): 1,173 ped ways (846 footway, 204 path, 89 steps, 17 cycleway,
  13 pedestrian, 4 corridor); 172 crossings; 68 bridges; 3 tunnels; 8 elevators.

## Left to the builder

Exact class widths in `ped_defaults.toml` (start from typical Indian road widths: 1.5 m on
primary and secondary, 1.2 m on residential), the dead-end heuristic details, preview colours.
Mark any such call in the plan.
