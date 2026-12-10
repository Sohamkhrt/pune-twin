"""Stage 01: clip OSM to the region and stage every layer as EPSG:32643 GeoParquet.

    python -m scripts.s01_stage [--pbf data/raw/osm/region-source.osm.pbf]

Output (data/stage/):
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
from shapely import wkb as shp_wkb
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
import shapely

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import geoparquet  # noqa: E402
from pune_twin.config import RAW_DIR, STAGE_DIR, load  # noqa: E402
from pune_twin.crs import _to_utm  # noqa: E402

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
    def __init__(self, geom_types: list[str]):
        self.ids: list[int] = []
        self.kind: list[str] = []
        self.tags: list[str] = []
        self.geom: list[bytes] = []
        self.geom_types = geom_types
        self.minx = self.miny = float("inf")
        self.maxx = self.maxy = float("-inf")

    def add(self, osm_id: int, kind: str, tags: dict, geom) -> None:
        self.ids.append(osm_id)
        self.kind.append(kind)
        self.tags.append(json.dumps(tags, ensure_ascii=False, separators=(",", ":")))
        self.geom.append(shp_wkb.dumps(geom))
        x0, y0, x1, y1 = geom.bounds
        self.minx, self.miny = min(self.minx, x0), min(self.miny, y0)
        self.maxx, self.maxy = max(self.maxx, x1), max(self.maxy, y1)

    def write(self, path: Path, epsg: int) -> int:
        bbox = (self.minx, self.miny, self.maxx, self.maxy) if self.ids else None
        return geoparquet.write(path, {"osm_id": self.ids, "osm_type": self.kind, "tags": self.tags},
                                self.geom, epsg, self.geom_types, bbox)


def is_control(tags: dict) -> bool:
    for k, allowed in CONTROL_KEYS.items():
        v = tags.get(k)
        if v is not None and (allowed is None or v in allowed):
            return True
    return False


def run(pbf: Path, out_dir: Path) -> dict[str, int]:
    cfg = load()
    bbox = cfg.bbox
    to_utm = _to_utm(cfg.epsg).transform

    def proj(geom):
        return shapely.transform(geom, lambda x, y: to_utm(x, y), interleaved=False)

    layers = {
        "roads": Layer(["LineString"]),
        "peds": Layer(["LineString"]),
        "buildings": Layer(["Polygon", "MultiPolygon"]),
        "control": Layer(["Point"]),
        "rail": Layer(["LineString"]),
        "landuse": Layer(["Polygon", "MultiPolygon"]),
    }
    keys = ("highway", "building", "building:part", "railway", "barrier", "traffic_calming",
            "crossing", "public_transport", "entrance", "footway", "sidewalk") + LANDUSE_KEYS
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
            if loc.valid() and bbox.contains(loc.lon, loc.lat) and is_control(tags):
                layers["control"].add(obj.id, "node", tags, proj(Point(loc.lon, loc.lat)))
            continue

        if obj.is_way():
            nodes = obj.nodes
            if len(nodes) < 2:
                continue
            try:
                # cheap reject before reading every node; a way crossing the edge is kept whole
                if not any(bbox.contains(n.lon, n.lat) for n in (nodes[0], nodes[len(nodes) // 2], nodes[-1])):
                    continue
                coords = [(n.lon, n.lat) for n in nodes]
            except osmium.InvalidLocationError:
                continue
            hw = tags.get("highway")
            line = None
            if hw and hw not in NON_NETWORK and not tags.get("area") == "yes":
                line = line or proj(LineString(coords))
                target = "peds" if hw in PED_HIGHWAYS else "roads"
                layers[target].add(obj.id, "way", tags, line)
            rw = tags.get("railway")
            if rw in {"rail", "subway", "light_rail", "monorail", "narrow_gauge", "construction", "proposed"}:
                line = line or proj(LineString(coords))
                layers["rail"].add(obj.id, "way", tags, line)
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
    print(f"Done in {time.time() - t0:,.0f} s: " + ", ".join(f"{k} {v:,}" for k, v in counts.items()))
    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pbf", type=Path, default=RAW_DIR / "osm" / "region-source.osm.pbf")
    ap.add_argument("--out", type=Path, default=STAGE_DIR)
    args = ap.parse_args()
    if not args.pbf.exists():
        sys.exit(f"{args.pbf} not found. Run: python -m scripts.s00_fetch")
    run(args.pbf, args.out)


if __name__ == "__main__":
    main()
