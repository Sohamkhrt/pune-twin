"""Stage 01: clip OSM to the region and stage every layer as EPSG:32643 GeoParquet.

    python -m scripts.s01_stage [--pbf data/raw/osm/region-source.osm.pbf]

Output (data/<area>/stage/):
    roads.parquet      every highway=* way used by vehicles (LineString)
    peds.parquet       footways, paths, steps, crossings, sidewalks (LineString)
    buildings.parquet  every building, incl. multipolygons (Polygon/MultiPolygon)
    control.parquet    signals, crossings, speed breakers, level crossings,
                       toll booths, bus stops, entrances (Point)
    rail.parquet       railway=* lines, incl. metro (LineString)
    landuse.parquet    landuse / amenity areas used to classify buildings (Polygon)

Every row keeps its OSM id and all its tags (as JSON), so later stages can
read any tag without re-parsing OSM. Geometry is UTM grid metres.

Works with pyosmium only (pip wheels on Windows, macOS, Linux). The first
run over the whole western-zone file takes a while because every tagged
object is checked against the region; later stages read the small Parquet.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import osmium
import osmium.filter
import pyarrow as pa
import pyarrow.parquet as pq
from shapely import wkb as shp_wkb
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
import shapely

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import geoparquet  # noqa: E402
from pune_twin import config  # noqa: E402
from pune_twin.config import AREAS, RAW_DIR, BBox, load  # noqa: E402
from pune_twin.crs import _to_utm  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402

# highway values that belong to the pedestrian graph rather than the road graph
PED_HIGHWAYS = {"footway", "path", "pedestrian", "steps", "corridor", "elevator", "bridleway", "cycleway"}
NON_NETWORK = {"proposed", "construction", "abandoned", "razed", "platform", "rest_area", "services", "bus_stop"}
CONTROL_KEYS = {
    "highway": {"traffic_signals", "crossing", "stop", "give_way", "bus_stop", "speed_camera",
                "turning_circle", "mini_roundabout", "street_lamp", "elevator"},
    "traffic_calming": None,                      # any value: bump, hump, table, ...
    "railway": {"level_crossing", "crossing", "station", "halt", "subway_entrance", "stop"},
    "barrier": {"toll_booth", "gate", "bollard", "lift_gate"},
    "crossing": None,
    "public_transport": {"platform", "stop_position", "station"},
    "entrance": None,
}
LANDUSE_KEYS = ("landuse", "amenity", "leisure", "military", "aeroway")


class Layer:
    def __init__(self, geom_types: list[str], with_nodes: bool = False):
        self.node_ids: list[list[int]] | None = [] if with_nodes else None
        self.ids: list[int] = []
        self.kind: list[str] = []
        self.tags: list[str] = []
        self.geom: list[bytes] = []
        self.geom_types = geom_types
        self.minx = self.miny = float("inf")
        self.maxx = self.maxy = float("-inf")

    def add(self, osm_id: int, kind: str, tags: dict, geom, node_ids: list[int] | None = None) -> None:
        if self.node_ids is not None:
            self.node_ids.append(node_ids or [])
        self.ids.append(osm_id)
        self.kind.append(kind)
        self.tags.append(json.dumps(tags, ensure_ascii=False, separators=(",", ":")))
        self.geom.append(shp_wkb.dumps(geom))
        x0, y0, x1, y1 = geom.bounds
        self.minx, self.miny = min(self.minx, x0), min(self.miny, y0)
        self.maxx, self.maxy = max(self.maxx, x1), max(self.maxy, y1)

    def write(self, path: Path, epsg: int) -> int:
        bbox = (self.minx, self.miny, self.maxx, self.maxy) if self.ids else None
        cols = {"osm_id": self.ids, "osm_type": self.kind, "tags": self.tags}
        if self.node_ids is not None:
            cols["node_ids"] = pa.array(self.node_ids, type=pa.list_(pa.int64()))
        return geoparquet.write(path, cols, self.geom, epsg, self.geom_types, bbox)


RESTRICTION_SCHEMA = pa.schema([
    ("relation_id", pa.int64()), ("restriction", pa.string()), ("from_way", pa.int64()),
    ("via_node", pa.int64()), ("via_ways", pa.list_(pa.int64())), ("to_way", pa.int64()),
    ("incomplete", pa.bool_()), ("tags", pa.string()),
])


def restriction_row(rel_id: int, tags: dict, members) -> dict:
    """One turn-restriction relation as a row. `incomplete` when from, via or to is missing,
    or when there are several from or to ways (no_entry / no_exit), which s03 does not model."""
    from_way = to_way = via_node = None
    via_ways: list[int] = []
    n_from = n_to = 0
    for m in members:
        if m.role == "from" and m.type == "w":
            from_way = m.ref
            n_from += 1
        elif m.role == "to" and m.type == "w":
            to_way = m.ref
            n_to += 1
        elif m.role == "via" and m.type == "n":
            via_node = m.ref
        elif m.role == "via" and m.type == "w":
            via_ways.append(m.ref)
    kind = tags.get("restriction") or tags.get("restriction:motorcar")
    return {
        "relation_id": rel_id, "restriction": kind, "from_way": from_way,
        "via_node": via_node, "via_ways": via_ways or None, "to_way": to_way,
        "incomplete": (from_way is None or to_way is None or (via_node is None and not via_ways)
                       or n_from > 1 or n_to > 1),
        "tags": json.dumps(tags, ensure_ascii=False, separators=(",", ":")),
    }


def is_control(tags: dict) -> bool:
    for k, allowed in CONTROL_KEYS.items():
        v = tags.get(k)
        if v is not None and (allowed is None or v in allowed):
            return True
    return False


def run(pbf: Path, out_dir: Path, bbox: BBox | None = None, buffer_m: float | None = None) -> dict[str, int]:
    """Stage `pbf` into `out_dir`. bbox None = region box; buffer_m None = config clip buffer.
    Ways and nodes are kept when any node lies inside bbox grown by buffer_m."""
    cfg = load()
    bbox = bbox or cfg.bbox
    clip = bbox.grown(cfg.clip_buffer_m if buffer_m is None else buffer_m)
    restrictions: list[dict] = []
    to_utm = _to_utm(cfg.epsg).transform

    def proj(geom):
        return shapely.transform(geom, lambda x, y: to_utm(x, y), interleaved=False)

    layers = {
        "roads": Layer(["LineString"], with_nodes=True),
        "peds": Layer(["LineString"]),
        "buildings": Layer(["Polygon", "MultiPolygon"]),
        "control": Layer(["Point"]),
        "rail": Layer(["LineString"]),
        "landuse": Layer(["Polygon", "MultiPolygon"]),
    }
    keys = ("highway", "building", "building:part", "railway", "barrier", "traffic_calming",
            "crossing", "public_transport", "entrance", "footway", "sidewalk", "restriction", "restriction:motorcar") + LANDUSE_KEYS
    fp = (osmium.FileProcessor(str(pbf))
          .with_locations()
          .with_areas()
          .with_filter(osmium.filter.KeyFilter(*keys)))

    seen = 0
    t0 = time.time()
    for obj in fp:
        seen += 1
        if seen % 1_000_000 == 0:
            print(f"  {seen:,} tagged objects checked, {time.time() - t0:,.0f} s")
        tags = dict(obj.tags)

        if obj.is_node():
            loc = obj.location
            if loc.valid() and clip.contains(loc.lon, loc.lat) and is_control(tags):
                layers["control"].add(obj.id, "node", tags, proj(Point(loc.lon, loc.lat)))
            continue

        if obj.is_way():
            nodes = obj.nodes
            if len(nodes) < 2:
                continue
            try:
                coords = [(n.lon, n.lat) for n in nodes]
            except osmium.InvalidLocationError:
                continue
            # keep the whole way if any node is inside the buffered area; s03 cuts at the true edge
            if not any(clip.contains(lon, lat) for lon, lat in coords):
                continue
            try:
                node_ids = [n.ref for n in nodes]
            except osmium.InvalidLocationError:
                continue
            hw = tags.get("highway")
            line = None
            if hw and hw not in NON_NETWORK and not tags.get("area") == "yes":
                line = line or proj(LineString(coords))
                target = "peds" if hw in PED_HIGHWAYS else "roads"
                layers[target].add(obj.id, "way", tags, line, node_ids)
            rw = tags.get("railway")
            if rw in {"rail", "subway", "light_rail", "monorail", "narrow_gauge", "construction", "proposed"}:
                line = line or proj(LineString(coords))
                layers["rail"].add(obj.id, "way", tags, line)
            continue

        if obj.is_relation():
            # restrictions are kept whatever the area: s03 drops those whose ways are absent
            if tags.get("type") == "restriction":
                restrictions.append(restriction_row(obj.id, tags, obj.members))
            continue

        if obj.is_area():
            if not any(k in tags for k in ("building", "building:part", *LANDUSE_KEYS)):
                continue
            polys = []
            try:
                for outer in obj.outer_rings():
                    shell = [(n.lon, n.lat) for n in outer]
                    holes = [[(n.lon, n.lat) for n in inner] for inner in obj.inner_rings(outer)]
                    if len(shell) >= 4:
                        polys.append(Polygon(shell, holes))
            except osmium.InvalidLocationError:
                continue
            if not polys:
                continue
            c = polys[0].exterior.coords[0]
            if not bbox.contains(c[0], c[1]):
                continue
            geom = proj(polys[0] if len(polys) == 1 else MultiPolygon(polys))
            if not geom.is_valid:
                geom = geom.buffer(0)
                if geom.is_empty:
                    continue
            src_type = "way" if obj.from_way() else "relation"
            src_id = obj.orig_id()
            if "building" in tags or "building:part" in tags:
                layers["buildings"].add(src_id, src_type, tags, geom)
            if any(k in tags for k in LANDUSE_KEYS):
                layers["landuse"].add(src_id, src_type, tags, geom)

    counts = {}
    for name, layer in layers.items():
        counts[name] = layer.write(out_dir / f"{name}.parquet", cfg.epsg)
    pq.write_table(pa.Table.from_pylist(restrictions, schema=RESTRICTION_SCHEMA),
                   out_dir / "restrictions.parquet", compression="zstd")
    counts["restrictions"] = len(restrictions)
    print(f"Done in {time.time() - t0:,.0f} s: " + ", ".join(f"{k} {v:,}" for k, v in counts.items()))
    return counts


def write_stage_preview(stage_dir: Path, out: Path, title: str, bbox: BBox) -> Path:
    """Staged roads coloured by highway class, plus the via nodes of turn restrictions."""
    rows = pq.read_table(stage_dir / "roads.parquet").to_pylist()
    feats = []
    for r in rows:
        tags = json.loads(r["tags"])
        feats.append({"geometry": r["geometry"], "osm_id": r["osm_id"], **tags,
                      "nodes": len(r["node_ids"])})
    node_xy: dict[int, tuple[float, float]] = {}
    for r in rows:
        for nid, xy in zip(r["node_ids"], shp_wkb.loads(r["geometry"]).coords):
            node_xy[nid] = xy
    vias, missing = [], 0
    for r in pq.read_table(stage_dir / "restrictions.parquet").to_pylist():
        if r["via_node"] in node_xy:
            vias.append({"geometry": shp_wkb.dumps(Point(node_xy[r["via_node"]])),
                         "relation_id": r["relation_id"], "restriction": r["restriction"],
                         "from_way": r["from_way"], "to_way": r["to_way"], "incomplete": r["incomplete"]})
        elif r["via_node"] is not None:
            missing += 1
    layers = [PreviewLayer("roads", "line", to_features(feats), color_by="highway"),
              PreviewLayer("turn restriction via nodes", "point", to_features(vias), color_by="restriction")]
    warnings = [f"{len(rows):,} road ways staged (area plus clip buffer)."]
    if missing:
        warnings.append(f"{missing:,} restrictions elsewhere in the source file are outside this area (s03 drops them).")
    return write_preview(out, title, layers, bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="region")
    ap.add_argument("--pbf", type=Path, default=RAW_DIR / "osm" / "region-source.osm.pbf")
    ap.add_argument("--out", type=Path, default=None, help="default: data/<area>/stage")
    ap.add_argument("--preview", action="store_true", help="write data/<area>/preview/00_stage.html")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve or open it")
    args = ap.parse_args(argv)
    if not args.pbf.exists():
        sys.exit(f"{args.pbf} not found. Run: python -m scripts.s00_fetch")
    out = args.out or config.area_dir(args.area) / "stage"
    bbox = load().areas[args.area]
    run(args.pbf, out, bbox=bbox)
    if args.preview:
        page = write_stage_preview(out, config.area_dir(args.area) / "preview" / "00_stage.html",
                                   f"Step 0: staged roads ({args.area})", bbox)
        print(f"Preview written: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
