"""Road network records shared by the s03_roads steps."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow.parquet as pq
from shapely import wkb

# not part of the drivable network
DROP_SERVICE = {"parking_aisle", "drive-through"}
MINOR_HIGHWAYS = {"service", "track"}


@dataclass
class RoadWay:
    way_id: int
    node_ids: list[int]
    coords: list[tuple[float, float]]   # EPSG:32643, aligned with node_ids
    tags: dict


@dataclass
class Link:
    """One direction of travel along one segment of a way, between two split nodes."""
    link_id: int
    way_id: int
    seg: int
    dir: int                            # +1 along the way's node order, -1 against it
    from_node: int
    to_node: int
    coords: list[tuple[float, float]]
    length_grid_m: float
    length_ground_m: float
    is_minor: bool
    tags: dict = field(default_factory=dict, repr=False)


@dataclass
class NodeInfo:
    node_id: int                        # OSM node id; negative for area-edge cut points
    x: float
    y: float
    degree: int
    is_junction: bool
    is_boundary: bool


def read_roads(stage_dir: Path) -> list[RoadWay]:
    """Staged road ways, minus parking aisles and drive-throughs."""
    out = []
    for r in pq.read_table(stage_dir / "roads.parquet").to_pylist():
        tags = json.loads(r["tags"])
        if tags.get("service") in DROP_SERVICE:
            continue
        coords = [(x, y) for x, y in wkb.loads(r["geometry"]).coords]
        if len(coords) != len(r["node_ids"]):
            continue  # cannot align geometry with node ids
        out.append(RoadWay(r["osm_id"], list(r["node_ids"]), coords, tags))
    return out
