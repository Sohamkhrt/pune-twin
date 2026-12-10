# s03_roads: directed road links, with a step-by-step map preview

Date: 2026-12-10. Phase: P1. Plan reference: pipeline script `03_roads` in
`Pune 1 1 transit sandbox implementation plan.pdf`.

## Intent

Turn the staged OSM roads into the road graph every later stage depends on:
directed links between junctions, with lanes, speeds, widths and their source,
plus turn bans, junction shapes, lane centrelines, stop lines and kerb lines.

The user wants to **see and check every step** before the next one starts. Each
step is run on a pilot area the user knows on the ground, and it produces a
map page in the browser. The user compares it with the real streets and catches
mistakes. A step is not finished until the user has looked at its page.

## Goals

- `s03_roads` produces correct directed links for the pilot area, then for the whole region.
- Every attribute value says where it came from: `osm`, `derived` (computed from other
  OSM tags) or `default` (from the defaults table).
- After each step, a single HTML map page shows the step's output over a street map and
  satellite imagery. The user can zoom, click a feature for its attributes, and switch the
  previous step's layer on for comparison.
- The preview tool can be reused by stages 04 to 11.

## Non-goals

- Signals, crossings and speed breakers on links (stage 04).
- Pedestrian graph and generated sidewalks (stage 05).
- Elevation. Flyovers keep `bridge`, `tunnel` and `layer` as attributes; heights come in stage 07.
- Lane-to-lane turn connectors inside junctions. The micro sim needs them in P2; they are a
  later addition to this stage.
- 3D rendering. The preview is a 2D check tool, not the P1 viewer.

## Anti-goals (failure even if it runs)

- A flyover or underpass joined to the road it crosses.
- A guessed value shown or stored as if it were mapped.
- Roads that cross the pilot edge, cut or dropped in a way that looks like a data error.
- A preview that needs a server, an install, or an account.

## Constraints

- Windows, PowerShell 5, 16 GB RAM. Python 3.15 venv. EPSG:32643 grid metres in storage.
- Traffic in India drives on the **left**. On a two-way road, the forward direction's lanes
  are on the left of the way's drawing direction.
- OSM tag text is untrusted input. The preview must not inject it as HTML.
- TDD: each step starts with failing tests on small synthetic OSM fixtures.

## Approaches considered (preview)

1. Static PNG per step. Fast to build, but no zoom, no click, no real map below it. Small
   errors (wrong lane count, missed split) are easy to miss.
2. **Chosen: single-file HTML map page per step.** Output over OSM streets and satellite
   imagery, zoom, click-to-inspect, previous step toggle. No server or install. Picked
   because checking against real streets is the whole point.
3. QGIS. Most powerful, but a large install and a learning curve for a check tool.

## Pilot area (user's choice)

Shivajinagar, FC Road, JM Road, Deccan, Ganeshkhind Road and University Chowk, Aundh, Baner.

```toml
[pilot]
name = "Shivajinagar, FC Road, Ganeshkhind, Aundh, Baner"
min_lon = 73.765
min_lat = 18.505
max_lon = 73.862
max_lat = 18.572
```

About 10.2 km x 7.4 km (~75 km2). It contains University Chowk (flyover), Lakdi Pul and
other river bridges, FC Road and JM Road, Shivajinagar station and bus stand, and Baner Road.

## Data path (my call)

- `s00_fetch` downloads the western-zone PBF once (about 1-2 GB). Unchanged.
- Config gains a `[pilot]` box. Scripts take `--area pilot|region` (default `region`).
  Outputs go to `data/<area>/stage/`, `data/<area>/roads/`, `data/<area>/preview/`.
  The existing region output path `data/stage/` moves to `data/region/stage/`.
- The first pilot `s01_stage` run scans the whole PBF (slow, once). Every rerun of
  `s03_roads` reads only the small pilot Parquet and should take seconds.

## Changes to s01_stage (step 0)

`s01_stage` currently stores each road as a LineString only. It drops OSM node ids and does
not stage relations other than multipolygons. Splitting at junctions needs node ids (so a
flyover is never joined to the road below by coincidence of coordinates), and turn bans
need restriction relations.

- `roads.parquet` gains `node_ids: list<int64>`, aligned with the LineString vertices.
- New `restrictions.parquet`: `relation_id`, `restriction` (value of `restriction=*` or
  `restriction:motorcar=*`), `from_way`, `via_node` (nullable), `via_ways` (list, nullable),
  `to_way`, `tags` (JSON). One row per relation; relations with missing members are kept and
  flagged `incomplete = true`.
- Clipping rule changes (my call). Today a way is kept only if its first, middle or last node
  is inside the box, so a way crossing the box with none of those inside is dropped silently.
  New rule: stage every way with **any** node inside the area grown by a 500 m buffer.
  `s03_roads` then cuts links at the true area edge and marks the cut nodes
  `is_boundary = true`. The preview draws boundary nodes distinctly, so an edge never looks
  like a dead end. The region run uses the same rule with its own box.

## s03_roads steps

Each step = tests first, then run on the pilot, then a preview page, then the user checks it,
then a commit.

| # | Step | Output (`data/<area>/roads/`) | Preview shows |
|---|---|---|---|
| 0 | `s01` keeps node ids and restrictions; preview tool; pilot config | staged pilot Parquet | raw staged roads over the street map |
| 1 | Split ways into directed links | `nodes.parquet`, `links.parquet` (topology + lengths) | each link in its own colour with direction arrows; junction nodes as dots |
| 2 | Attributes and defaults | `links.parquet` gains attribute + source columns | colour by lanes per direction; dashed where any value is `default`; popup with every value and its source |
| 3 | Turn restrictions | `turn_bans.parquet` | banned turn arrows at junctions; flagged incomplete relations |
| 4 | Junction shapes | `junctions.parquet` | filled junction polygons, links cut back to their edges |
| 5 | Lanes, stop lines, kerbs | `lanes.parquet`, `stoplines.parquet`, `kerbs.parquet` | lane centrelines, stop lines, kerb lines, best checked on satellite |
| 6 | Whole region run | region outputs + report | per-ward share of defaulted lanes, speeds, widths |

### Which roads go in the graph (my call)

- Every vehicle `highway` class that s01 stages, including `service` and `track`, because
  stage 06 snaps buildings to their access roads.
- Left out: `service=parking_aisle` and `service=drive-through` (not part of the network).
- Each link gets `is_minor = true` for `service` and `track`. Minor links do not create
  junction clusters in step 4, and are excluded from the per-ward default statistics.
  The preview can hide them with one checkbox.

### Step 1: directed links

- Split a way at every node shared with another road way, and at its end nodes.
  A node shared only by two ways that simply continue each other (degree 2) is not a junction;
  the links stay split there only if the way ends there.
- Direction: `oneway=yes|true|1` forward only; `oneway=-1|reverse` backward only;
  `junction=roundabout|circular` and `highway=motorway` imply oneway unless `oneway=no`;
  otherwise two links, one per direction, the backward one with reversed geometry.
- `link_id`: deterministic int64 from `(way_id, segment index, direction)`, so ids survive
  reruns while OSM is unchanged.
- Columns: `link_id, way_id, seg, dir (+1/-1), from_node, to_node, length_grid_m,
  length_ground_m`, geometry in drawing order of travel. `length_ground_m` uses
  `crs.ground_length()` at the link midpoint.
- `nodes.parquet`: `node_id, degree, is_junction`, point geometry.

### Step 2: attributes and defaults

- From OSM: `highway` class, `lanes`, `lanes:forward`, `lanes:backward`, `maxspeed`
  (km/h; parse `mph`, `km/h`, bare numbers; unknown text goes to default and is logged),
  `width` (metres; parse `m` suffix), `surface`, `bridge`, `tunnel`, `layer`, `junction`,
  `oneway`, `name`.
- Derived: total `lanes` on a two-way road with no per-direction tags is split evenly;
  an odd lane goes to forward. Source = `derived`.
- Defaults come from a new editable file `config/road_defaults.toml`, one row per
  `highway` class: lanes per direction, speed km/h, lane width m. Starting values are my
  estimates, marked in the file as unverified, for the user to adjust.
- Each attribute has a `src_<attr>` column in `{osm, derived, default}`.
- Carriageway width (my call): the OSM `width` tag is read as carriageway only, kerb to kerb.
  If present, it wins (`src_width = osm`). Otherwise width = total lanes x lane width
  (`derived`, or `default` if the lanes were defaulted). If both exist and differ by more
  than 30 %, the tag still wins and the link is listed in a warnings table on the preview.
  Kerb lines (step 5) and junction setbacks (step 4) both use this width.

### Step 3: turn restrictions

- `no_*` bans the from-link to to-link turn at the via node. `only_*` bans every other
  outgoing link at the via node for that from-link.
- Via-way restrictions are stored as a sequence `(from_link, via_links[], to_link)`.
- Restrictions whose members fall outside the area or do not touch the via node are kept
  out of `turn_bans` and listed in a warnings table shown on the preview.

### Step 4: junction shapes

- Junction nodes closer than a merge distance (default 20 m, in config) form one junction
  cluster, so a chowk drawn as several OSM nodes (dual carriageways) becomes one junction.
  Only junctions between non-minor links seed a cluster.
- Graph contract (my call): steps 1 to 3 stay as they are, keyed by OSM node ids. Step 4 is
  additive: `nodes.parquet` gains `junction_id`; `links.parquet` gains `from_junction`,
  `to_junction`, `internal` (true for short links inside a cluster) and a trimmed
  `geometry_trimmed`; `turn_bans.parquet` gains `via_junction`. Later stages (04 to 11 and
  the Rust engine) use junction ids and skip internal links for routing between junctions.
  No earlier step needs redoing.
- Each incident link is cut back by a setback from the largest half-width of the other
  incoming roads, plus a margin. The polygon joins the kerb corner points of the cut-back
  links in angular order.
- The polygon algorithm details are the builder's call, as long as dual-carriageway chowks
  and T-junctions in the pilot look right to the user.

### Step 5: lanes, stop lines, kerbs

- Lane centrelines: offset from the way centreline by lane width. Left-hand traffic: forward
  lanes on the left of the drawing direction. Oneway roads are centred on the way.
- Kerb lines: offset +/- half the total width.
- Stop lines: across the approach lanes only, at the edge of the junction polygon.

## Preview tool

- `pune_twin/preview.py`, called by each stage with `--preview`, writes
  `data/<area>/preview/<step>.html`, then the run prints the path. On Windows the run
  opens it (`os.startfile`) unless `--no-open`.
- One self-contained HTML file. Layers converted to WGS84 GeoJSON and embedded inline
  (escape `</` in the JSON). MapLibre GL JS from a pinned CDN version with an SRI hash.
- Base maps: OpenStreetMap standard tiles (with attribution) and a satellite option.
  The satellite source is the builder's call; it must be free for personal use without a key.
- Popups are built with `textContent`, never `innerHTML`, because OSM tags are untrusted.
- Layer list: real checkboxes, keyboard reachable, with a legend. "Previous step" toggle
  shows the prior step's main layer.
- UI design goes through the frontend-design skill; contrast and keyboard access through
  the accessibility review.

## Testing

- Synthetic PBF fixtures written with pyosmium in tests: T-junction, four-way, two-way vs
  oneway vs `oneway=-1`, roundabout, flyover crossing with no shared node, a way that
  continues through a degree-2 node, `no_right_turn` and `only_straight_on` relations,
  a via-way restriction, lane and speed tag variants.
- Length check: `length_ground_m` within 0.1 % of the geodesic length for sample links.
- Preview test: the HTML file is written, contains each layer, and a tag value containing
  `</script><img onerror=...>` is escaped.
- Perf budget test: `s03_roads` on the pilot area finishes in under 60 s and stays under
  2 GB RAM. The region budget is set after the first region run is measured.

## Left to the builder

- Internal module layout under `pipeline/pune_twin/` and `pipeline/scripts/s03_roads.py`.
- Junction polygon algorithm details (within the rules above).
- Satellite tile source (within the rules above).
- Starting values in `config/road_defaults.toml`.
