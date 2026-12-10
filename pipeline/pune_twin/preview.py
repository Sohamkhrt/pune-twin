"""Single-file HTML map preview for checking a pipeline step against the real streets.

Each stage calls `write_preview` with its layers. The page is one self-contained file:
data is embedded inline, MapLibre GL JS comes from a pinned CDN build with an SRI hash,
and the base maps are OpenStreetMap streets and Esri World Imagery (keyless, personal use).

Open the page through `serve` (http://127.0.0.1), not as a file: MapLibre's GeoJSON worker
does not load data on file:// pages, and OSM tiles need an http Referer.

OSM tag text is untrusted: the JSON is embedded with every `<` escaped, and the page
builds popups with `textContent` only.
"""
from __future__ import annotations

import json
import functools
import http.server
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import shapely
from shapely import wkb
from shapely.geometry import mapping

from .config import BBox
from .crs import _to_wgs

MAPLIBRE_VERSION = "5.24.1"
MAPLIBRE_JS_SRI = "sha384-nXMl9YiLoSG5KBPTFgvxVuIqQQcqIvo0bFrvoEaGJC6r7IibIzF1S36Zbf/sKBtL"
MAPLIBRE_CSS_SRI = "sha384-uTttxo/aOKbdE5RlD/SPzSDoDmNvGlUYPjONi2MN/b7c9HPSvW07OIuyP7uL6jxK"
TEMPLATE = Path(__file__).with_name("preview_template.html")


@dataclass
class PreviewLayer:
    name: str
    kind: Literal["line", "point", "fill"]
    features: list[dict]
    color_by: str | None = None      # property whose values get distinct colours and a legend
    dashed_if: str | None = None     # boolean property: true draws the line dashed
    visible: bool = True
    group: str = "this step"         # "this step" or "previous step"
    arrows: bool = False             # direction arrows; lines drawn offset to their right side
    legend: bool = True              # list color_by values in the panel


def to_features(rows: list[dict], geom_key: str = "geometry", props: list[str] | None = None,
                epsg: int = 32643) -> list[dict]:
    """Rows with WKB geometry in `epsg` to WGS84 GeoJSON Feature dicts."""
    to_wgs = _to_wgs(epsg).transform
    out = []
    for r in rows:
        g = shapely.transform(wkb.loads(r[geom_key]), lambda x, y: to_wgs(x, y), interleaved=False)
        keys = props if props is not None else [k for k in r if k != geom_key]
        out.append({"type": "Feature", "geometry": mapping(g),
                    "properties": {k: _plain(r.get(k)) for k in keys}})
    return out


def _plain(v):
    if isinstance(v, (bytes, bytearray)):
        return None
    if isinstance(v, float) and v != v:  # NaN
        return None
    return v


def _embed(obj) -> str:
    """JSON safe inside a <script> element: no `<` survives, so no `</script>` either."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def write_preview(path: Path, title: str, layers: list[PreviewLayer], bbox: BBox,
                  warnings: list[str] = (), base: Literal["osm", "sat"] = "osm") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "title": title,
        "bbox": [bbox.min_lon, bbox.min_lat, bbox.max_lon, bbox.max_lat],
        "layers": [asdict(layer) for layer in layers],
        "warnings": list(warnings),
        "base": base,
    }
    html = (TEMPLATE.read_text(encoding="utf-8")
            .replace("{{VERSION}}", MAPLIBRE_VERSION)
            .replace("{{JS_SRI}}", MAPLIBRE_JS_SRI)
            .replace("{{CSS_SRI}}", MAPLIBRE_CSS_SRI)
            .replace("{{TITLE}}", _html_text(title))
            .replace("{{DATA}}", _embed(data)))
    path.write_text(html, encoding="utf-8")
    return path


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def make_server(directory: Path, port: int = 8765) -> http.server.ThreadingHTTPServer:
    """Static server for `directory`, bound to 127.0.0.1 only. port=0 picks a free port."""
    handler = functools.partial(_QuietHandler, directory=str(directory))
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)


def serve(page: Path, port: int = 8765, open_browser: bool = True) -> None:
    """Serve the page's folder on 127.0.0.1 and open it. Blocks until Ctrl+C."""
    srv = make_server(page.parent, port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/{page.name}"
    print(f"Preview at {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def _html_text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
