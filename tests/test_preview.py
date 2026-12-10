"""Single-file map preview page."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from shapely import wkb
from shapely.geometry import LineString, Point

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import crs  # noqa: E402
from pune_twin.config import load  # noqa: E402
from pune_twin.preview import PreviewLayer, to_features, write_preview  # noqa: E402

PILOT = load().areas["pilot"]


def _utm(lon, lat):
    t = crs._to_utm(32643).transform
    return t(lon, lat)


def _line_layer(name="roads", road_name="FC Road"):
    a, b = _utm(73.840, 18.525), _utm(73.841, 18.526)
    rows = [{"geometry": wkb.dumps(LineString([a, b])), "osm_id": 1, "name": road_name, "highway": "primary"}]
    return PreviewLayer(name, "line", to_features(rows), color_by="highway")


def test_preview_contains_layers_and_title(tmp_path):
    pts = [{"geometry": wkb.dumps(Point(_utm(73.84, 18.525))), "osm_id": 2}]
    p = write_preview(tmp_path / "x.html", "Step 0", [_line_layer(), PreviewLayer("via nodes", "point", to_features(pts))], PILOT)
    html = p.read_text(encoding="utf-8")
    assert "maplibre-gl" in html and 'integrity="sha384-' in html
    assert '"name":"roads"' in html.replace(" ", "")
    assert '"name":"via nodes"' in html.replace('": "', '":"')
    assert "<title>Step 0" in html


def test_untrusted_tag_text_is_escaped(tmp_path):
    evil = "</script><img src=x onerror=alert(1)>"
    html = write_preview(tmp_path / "x.html", "t", [_line_layer(road_name=evil)], PILOT).read_text("utf-8")
    assert "</script><img" not in html
    assert "innerHTML" not in html


def test_to_features_reprojects_to_wgs84():
    f = to_features([{"geometry": wkb.dumps(Point(_utm(73.8567, 18.5204))), "osm_id": 5}])[0]
    lon, lat = f["geometry"]["coordinates"]
    assert lon == pytest.approx(73.8567, abs=1e-6) and lat == pytest.approx(18.5204, abs=1e-6)
    assert f["properties"]["osm_id"] == 5


def test_preview_server_binds_localhost_only(tmp_path):
    import threading
    import urllib.request

    from pune_twin.preview import make_server

    (tmp_path / "a.html").write_text("<p>ok</p>", encoding="utf-8")
    srv = make_server(tmp_path, port=0)
    try:
        host, port = srv.server_address[:2]
        assert host == "127.0.0.1"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/a.html", timeout=5).read()
        assert body == b"<p>ok</p>"
    finally:
        srv.shutdown()
        srv.server_close()


def test_template_adds_layers_without_waiting_for_base_tiles():
    from pune_twin.preview import TEMPLATE

    js = TEMPLATE.read_text(encoding="utf-8")
    assert 'map.once("style.load"' in js and 'map.on("load"' not in js


def test_street_base_map_does_not_use_osm_tile_servers():
    """tile.openstreetmap.org blocks requests with no Referer (local pages)."""
    from pune_twin.preview import TEMPLATE

    js = TEMPLATE.read_text(encoding="utf-8")
    assert "tile.openstreetmap.org" not in js and "cartocdn" not in js
    assert "World_Street_Map" in js


def test_preview_can_open_on_satellite(tmp_path):
    html = write_preview(tmp_path / "x.html", "t", [_line_layer()], PILOT, base="sat").read_text("utf-8")
    assert '"base":"sat"' in html
    from pune_twin.preview import TEMPLATE
    assert "setBase(DATA.base" in TEMPLATE.read_text(encoding="utf-8")
