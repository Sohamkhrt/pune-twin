"""Stage 09: attribute layers no open source provides, started from defaults and marked inferred.

    python -m scripts.s09_layers --area pilot --preview

Per link: encroachment, street parking, potholes, footpath quality and lighting, from defaults by road
class scaled by the land use around the link (config/layer_defaults.toml). Mapped street lamps raise a
link's lit share. Per bus stop: shelter quality (the shelter tag if mapped, else a default).
Every row carries src and edited=false; the viewer sets edited when someone overrides a value.

Needs data/<area>/stage (s01), data/<area>/roads (s03 step 5) and data/<area>/buildings (s06).

Output (data/<area>/layers/):
    link_layers.parquet  one row per link with defaults
    stops.parquet        one row per bus stop: shelter_quality, link_id (-1 if no link within reach)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from shapely import wkb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin import config, geoparquet  # noqa: E402
from pune_twin import layers as ly  # noqa: E402
from pune_twin.config import AREAS, BBox, load  # noqa: E402
from pune_twin.preview import PreviewLayer, serve, to_features, write_preview  # noqa: E402


def read_inputs(base: Path):
    links = pq.read_table(base / "roads" / "links.parquet",
                          columns=["link_id", "highway", "is_minor", "internal", "geometry"]).to_pylist()
    links = [l for l in links if not l["internal"]]
    for l in links:
        l["geom"] = wkb.loads(l["geometry"])
    b = pq.read_table(base / "buildings" / "buildings.parquet", columns=["use_class", "drive_link_id"])
    lamps, stops = [], []
    for r in pq.read_table(base / "stage" / "control.parquet").to_pylist():
        tags = json.loads(r["tags"])
        if tags.get("highway") == "street_lamp":
            lamps.append(wkb.loads(r["geometry"]))
        elif tags.get("highway") == "bus_stop":
            stops.append({"osm_id": r["osm_id"], "tags": tags, "geom": wkb.loads(r["geometry"])})
    return links, b.column("drive_link_id").to_pylist(), b.column("use_class").to_pylist(), lamps, stops


def build_links(links, use_by_link, lamp_rate, d) -> list[dict]:
    rows = []
    for l, rate in zip(links, lamp_rate):
        use = use_by_link.get(l["link_id"])
        v = ly.link_values(l["highway"], use, d)
        if v is None:
            continue
        lit_src = "default"
        if rate > 0:
            v["lighting"] = min(1.0, v["lighting"] + d["lighting"]["per_lamp_per_100m"] * rate)
            lit_src = "mapped lamps"
        rows.append({"link_id": l["link_id"], "highway": l["highway"], "use_class": use or "other",
                     **{k: round(v[k], 3) for k in ly.FIELDS}, "lighting_src": lit_src,
                     "src": "inferred", "edited": False, "geom": l["geom"]})
    return rows


def build_stops(stops, links, d) -> list[dict]:
    idx, dist = ly.snap_stops([s["geom"] for s in stops], [l["geom"] for l in links], d["shelter"]["snap_m"])
    rows = []
    for s, i, dd in zip(stops, idx, dist):
        q, src = ly.shelter_quality(s["tags"], d)
        rows.append({"osm_id": s["osm_id"], "shelter_quality": q, "shelter_src": src,
                     "link_id": links[i]["link_id"] if i >= 0 else -1,
                     "link_dist_m": round(float(dd), 1) if i >= 0 else float("nan"),
                     "src": "inferred", "edited": False, "geom": s["geom"]})
    return rows


def write_rows(path: Path, rows: list[dict], epsg: int, geom_type: str) -> None:
    keys = [k for k in rows[0] if k != "geom"] if rows else []
    geoparquet.write(path, {k: [r[k] for r in rows] for k in keys}, [wkb.dumps(r["geom"]) for r in rows],
                     epsg, [geom_type])


def preview_layers(page: Path, rows: list[dict], stops: list[dict], bbox: BBox, title: str, epsg: int) -> Path:
    def band(v):
        return "poor (under 0.3)" if v < 0.3 else "fair (0.3 to 0.5)" if v < 0.5 else "good (0.5 or more)"
    main = [r for r in rows if r["highway"] not in ("service", "track")]
    feats = [{"geometry": wkb.dumps(r["geom"]), "footpath": band(r["footpath_quality"]),
              "class": r["highway"], "land use": r["use_class"], "parking": r["parking"],
              "encroachment": r["encroachment"], "potholes/km": r["potholes_per_km"], "lit": r["lighting"]}
             for r in main]
    pts = [{"geometry": wkb.dumps(s["geom"]), "shelter": s["shelter_quality"], "from": s["shelter_src"]}
           for s in stops]
    warnings = [f"{len(rows):,} links with inferred layers; page shows the {len(main):,} non-service ones.",
                "All values are defaults by road class and land use, not measurements."]
    return write_preview(page, title, [PreviewLayer("footpath quality", "line", to_features(feats, epsg=epsg),
                                                    color_by="footpath"),
                                       PreviewLayer("bus stops", "point", to_features(pts, epsg=epsg),
                                                    color_by="from")], bbox, warnings)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--area", choices=AREAS, default="pilot")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--no-open", action="store_true", help="write the preview but do not serve it")
    args = ap.parse_args(argv)
    cfg = load()
    bbox = cfg.areas[args.area]
    base = config.area_dir(args.area)
    out = base / "layers"
    if not (base / "roads" / "links.parquet").exists() or not (base / "buildings" / "buildings.parquet").exists():
        sys.exit(f"{base} incomplete. Run: python -m scripts.s03_roads --area {args.area} --step 5, "
                 f"then python -m scripts.s06_buildings --area {args.area}")
    t0 = time.time()
    d = ly.load_defaults()
    links, b_link, b_use, lamps, stops = read_inputs(base)
    use_by_link = ly.dominant_use(b_link, b_use)
    rate = ly.lamps_per_100m([l["geom"] for l in links], np.array(lamps, dtype=object), d["lighting"]["lamp_reach_m"])
    rows = build_links(links, use_by_link, rate, d)
    srows = build_stops(stops, links, d)
    out.mkdir(parents=True, exist_ok=True)
    write_rows(out / "link_layers.parquet", rows, cfg.epsg, "LineString")
    write_rows(out / "stops.parquet", srows, cfg.epsg, "Point")
    print(f"{len(rows):,} links ({sum(r['lighting_src'] != 'default' for r in rows):,} with mapped lamps), "
          f"{len(srows):,} bus stops ({sum(s['link_id'] < 0 for s in srows)} not near a link), "
          f"{len(lamps):,} street lamps")
    print(f"Wrote {out} in {time.time() - t0:,.1f} s")
    if args.preview:
        page = preview_layers(base / "preview" / "22_layers.html", rows, srows, bbox, f"Attribute layers ({args.area})",
                              cfg.epsg)
        print(f"Preview: {page}")
        if not args.no_open:
            serve(page)


if __name__ == "__main__":
    main()
