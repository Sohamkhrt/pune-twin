# s04_control: signals, crossings, speed breakers and other controls on links

Date: 2026-12-11. Phase: P1. Plan reference: pipeline script `04_control` in
`Pune 1 1 transit sandbox implementation plan.pdf`:

> Attach traffic_signals, crossing, traffic_calming=bump (speed breakers),
> railway=level_crossing and barrier=toll_booth nodes to links. Infer likely signals at
> major-road junctions with none mapped. Give every signal a default phase plan from its
> junction shape.

Design approved by Claude under the user's standing approval (2026-12-11: "self-approve
design, show the pilot map page after each step").

## Inputs

- `data/<area>/stage/control.parquet` (s01): OSM control nodes, tags JSON, Point in grid metres.
- `data/<area>/stage/roads.parquet` (s01): way node ids, to tell which control nodes lie on a way.
- `data/<area>/roads/links.parquet`, `nodes.parquet`, `junctions.parquet` (s03 step 5 output).

s04 reads s03's parquet output. It never rebuilds the road network.

## Output (`data/<area>/control/`)

- `controls.parquet`: one row per control per affected link direction. Columns: `control_id`
  (OSM node id, or negative for inferred), `kind`, `subtype`, `link_id`, `offset_m` (ground
  metres from the link start, in the direction of travel), `junction_id` (signals only, else
  null), `src` (`osm`, `snapped`, `inferred`), tags JSON, Point geometry.
- `signals.parquet`: one row per signal controller. Columns: `controller_id`, `junction_id`
  (null for a mid-block pedestrian signal), `src` (`osm` or `inferred`), `phases`, `cycle_s`,
  Point geometry (junction centroid or the signal node).
- `signal_phases.parquet`: one row per phase. Columns: `controller_id`, `phase`, `start_s`,
  `green_s`, `amber_s`, `all_red_s`, `approach_links` (list of link ids), `src` = `default`.

## Kinds

| kind | OSM tags | subtype |
|---|---|---|
| signal | `highway=traffic_signals` | `junction` or `midblock` |
| crossing | `highway=crossing` or a bare `crossing=*` | `crossing` value (`marked`, `unmarked`, `traffic_signals`, ...), else `unknown` |
| calming | `traffic_calming` in bump, hump, table, cushion, rumble_strip, yes | tag value |
| stop / give_way | `highway=stop`, `highway=give_way` | none |
| level_crossing | `railway=level_crossing` | none |
| toll | `barrier=toll_booth` | none |

Gates, bollards, lift gates, bus stops and lamps are not controls here (gates are access
rules for a later step; bus stops belong to transit).

## Steps (run up to `--step`, each with `--preview`)

1. **Attach mapped controls.** A control node that is a vertex of a road way attaches to that
   way's links (src `osm`): the link whose geometry passes within 0.5 m of the node, both
   directions of a two-way road. `direction=forward|backward` (or
   `traffic_signals:direction`) limits it to one direction. A node on no way snaps to the
   nearest non-minor link within 10 m (src `snapped`, both directions of that segment).
   Anything else is unattached and counted in the page warnings. Control nodes outside the area
   polygon are dropped first (s01 stages whole ways, so their nodes reach past the area). At a
   split node only the links ending there carry the control. A signal belongs to a junction
   when its node is a node of that junction, or within 40 m upstream of it along the attached
   link. Otherwise it is a mid-block pedestrian signal.
2. **Infer signals.** A junction gets an inferred signal (src `inferred`) when: no mapped
   signal belongs to it; it has 3 or more non-internal, non-minor trunk/primary/secondary arms
   (not `_link`) carrying 2 or more road names (an unnamed way counts as its own road), so two
   different major roads meet; no arm is a roundabout or motorway; and the entering approaches
   form 2 or more phases (traffic entering from one road only needs no signal).
   Inferred controls get one row per approach link at the stop line (offset = link length).
3. **Phase plans.** One controller per signalised junction (mapped or inferred), and one per
   mid-block signal. Approaches = links entering the junction (`to_junction` = it, not
   internal). Approach bearing = bearing of its last 20 m. Pair approaches whose bearings
   differ by 180 ± 35 degrees into one phase (opposing through movements); each unpaired
   approach is its own phase. Cap 4 phases (extra approaches join the phase with the nearest
   bearing). Timing: amber 3 s, all-red 2 s, min green 10 s; cycle 120 s if any arm is trunk or
   primary, 90 s if secondary, else 60 s; green split in proportion to the summed lanes of each
   phase's approaches. Mid-block signal: 60 s cycle, road green 40 s, walk 10 s, each + 5 s clearance.
4. **Coverage report and perf budget.** Per 2 km cell: signalised junctions, share inferred,
   crossings, calming. Region perf budget test like s03's.

## Previews

1. Controls coloured by kind over the street map, link attachment shown as a short tick.
2. Mapped vs inferred signals, coloured by src; candidate junctions that failed a rule hidden.
3. Each controller's approaches coloured by phase number, with cycle in the popup.
4. Coverage grid coloured by share inferred.

## Testing

TDD per step with tiny synthetic networks (like `tests/test_s03_*`): node-on-way attach,
direction tag, snap distance limit, junction vs mid-block, inference rules (each rule's
negative case), phase pairing for a 4-arm cross, T, 5-arm, timing sums to the cycle.

## Rulings

- Thresholds (0.5 m, 10 m, 40 m, 35 degrees, cycle lengths) are module constants, not config:
  fixed estimates, no user yet needs to tune them.
- Pune's free left turns are not modelled in P1 phase plans.
- Inference rule tuned on the pilot (2026-12-11): ">=3 arms, 2 major" gave 839 inferred vs 78
  mapped (every side lane off a secondary road qualified). ">=3 major arms" gave 285, ">=4" 209.
  The two-road-names rule gives 94, and 74 after dropping one-road (1-phase) junctions.
- Mapped signals at a junction with no entering main approach get no controller (none in pilot).
