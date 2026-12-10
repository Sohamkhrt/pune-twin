"""Stage 00: download raw inputs into data/raw and record them in a manifest.

    python -m scripts.s00_fetch            # OSM + DEM
    python -m scripts.s00_fetch --dem-only

* OSM: Geofabrik India western zone (falls back to all of India).
* DEM: every Copernicus GLO-30 1x1 degree tile touching the region bbox.
* GTFS: not downloaded. Put your PMPML zip at data/raw/gtfs/pmpml.zip.

Downloads resume if interrupted, and are skipped if already complete.
data/raw/manifest.json records URL, size, SHA-256 and date for each file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pune_twin.config import RAW_DIR, load  # noqa: E402

CHUNK = 1 << 20


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, dest: Path) -> bool:
    """Download with resume. Returns False on HTTP 404 so callers can fall back."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    head = requests.head(url, allow_redirects=True, timeout=60)
    if head.status_code == 404:
        return False
    head.raise_for_status()
    total = int(head.headers.get("Content-Length", 0))
    if dest.exists() and (total == 0 or dest.stat().st_size == total):
        print(f"  already have {dest.name}")
        return True
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    with requests.get(url, headers=headers, stream=True, timeout=120) as r:
        r.raise_for_status()
        mode = "ab" if have and r.status_code == 206 else "wb"
        done = have if mode == "ab" else 0
        with open(part, mode) as f:
            for block in r.iter_content(CHUNK):
                f.write(block)
                done += len(block)
                if total:
                    print(f"\r  {dest.name}: {done / 1e6:,.0f} / {total / 1e6:,.0f} MB", end="")
    print()
    part.replace(dest)
    return True


def dem_tiles(cfg) -> list[tuple[str, str]]:
    """Copernicus tile name parts (e.g. 'N18', 'E073') covering the bbox."""
    b = cfg.bbox
    tiles = []
    for lat in range(math.floor(b.min_lat), math.floor(b.max_lat) + 1):
        for lon in range(math.floor(b.min_lon), math.floor(b.max_lon) + 1):
            tiles.append((f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}",
                          f"{'E' if lon >= 0 else 'W'}{abs(lon):03d}"))
    return tiles


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dem-only", action="store_true")
    ap.add_argument("--osm-only", action="store_true")
    args = ap.parse_args()
    cfg = load()
    manifest_path = RAW_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}

    def record(key: str, url: str, path: Path) -> None:
        manifest[key] = {
            "url": url,
            "path": str(path.relative_to(RAW_DIR)),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
            "fetched": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2))

    if not args.dem_only:
        print("OSM extract")
        dest = RAW_DIR / "osm" / "region-source.osm.pbf"
        url = cfg.osm_url
        if not download(url, dest):
            print("  western zone not found, falling back to all of India")
            url = cfg.osm_fallback_url
            if not download(url, dest):
                sys.exit(f"Could not download OSM from {cfg.osm_url} or {url}")
        record("osm", url, dest)

    if not args.osm_only:
        print("Copernicus GLO-30 DEM tiles")
        for lat, lon in dem_tiles(cfg):
            url = cfg.dem_url_template.format(lat=lat, lon=lon)
            dest = RAW_DIR / "dem" / f"cop30_{lat}_{lon}.tif"
            if download(url, dest):
                record(f"dem_{lat}_{lon}", url, dest)
            else:
                print(f"  no public tile for {lat} {lon} (ocean or unreleased)")

    gtfs = RAW_DIR / "gtfs" / "pmpml.zip"
    if gtfs.exists():
        record("gtfs_pmpml", "local file", gtfs)
    else:
        print(f"GTFS: put the PMPML feed at {gtfs} when you have it")
    print(f"Manifest: {manifest_path}")


if __name__ == "__main__":
    main()
