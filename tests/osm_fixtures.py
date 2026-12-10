"""Write tiny synthetic OSM files for pipeline tests."""
from __future__ import annotations

from pathlib import Path

import osmium


def write_pbf(path: Path, nodes: dict[int, tuple[float, float]],
              ways: list[tuple[int, list[int], dict]],
              relations: list[tuple[int, list[tuple[str, int, str]], dict]] = (),
              node_tags: dict[int, dict] | None = None) -> Path:
    """nodes: id -> (lon, lat). ways: (id, node ids, tags).
    relations: (id, [(\"w\"|\"n\", ref, role)], tags)."""
    node_tags = node_tags or {}
    w = osmium.SimpleWriter(str(path))
    for i, ll in sorted(nodes.items()):
        w.add_node(osmium.osm.mutable.Node(id=i, location=ll, tags=node_tags.get(i, {})))
    for wid, refs, tags in ways:
        w.add_way(osmium.osm.mutable.Way(id=wid, nodes=refs, tags=tags))
    for rid, members, tags in relations:
        w.add_relation(osmium.osm.mutable.Relation(id=rid, members=members, tags=tags))
    w.close()
    return path
