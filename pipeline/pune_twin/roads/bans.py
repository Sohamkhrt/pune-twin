"""s03 step 3: OSM turn-restriction relations as banned link-to-link movements.

A `no_*` relation bans one movement. An `only_*` relation bans every other movement out of
the last via point (including the U-turn) for the same approach.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field

from .model import Link

MAX_VIA_LINKS = 20


@dataclass
class Ban:
    relation_id: int
    kind: str
    from_link: int
    via_node: int | None
    via_links: list[int] = field(default_factory=list)
    to_link: int = 0
    exceptions: list[str] = field(default_factory=list)   # vehicle classes exempt (OSM except=)


def _via_path(start: int, via_ways: set[int], out_of: dict[int, list[Link]],
              ends: set[int]) -> list[Link] | None:
    """Links along the via ways from `start` to any node in `ends`, depth-first."""
    stack: list[tuple[int, list[Link]]] = [(start, [])]
    while stack:
        node, path = stack.pop()
        if path and node in ends:
            return path
        if len(path) >= MAX_VIA_LINKS:
            continue
        seen = {l.from_node for l in path}
        for l in out_of.get(node, []):
            if l.way_id in via_ways and l.to_node not in seen and l.to_node != start:
                stack.append((l.to_node, path + [l]))
    return None


def build_bans(restrictions: list[dict], links: list[Link]) -> tuple[list[Ban], list[str]]:
    by_way: dict[int, list[Link]] = defaultdict(list)
    out_of: dict[int, list[Link]] = defaultdict(list)
    for l in links:
        by_way[l.way_id].append(l)
        out_of[l.from_node].append(l)

    bans: list[Ban] = []
    warnings: list[str] = []
    for r in restrictions:
        rid, kind = r["relation_id"], r["restriction"] or ""
        tag = f"Relation {rid} ({kind or 'no type'})"
        if r["incomplete"] or not kind.startswith(("no_", "only_")):
            warnings.append(f"{tag}: missing from, via or to member, several from or to ways, or unsupported type; skipped.")
            continue
        if r["from_way"] not in by_way or r["to_way"] not in by_way:
            warnings.append(f"{tag}: from or to road is outside this area; skipped.")
            continue
        via_ways = set(r["via_ways"] or [])
        if via_ways and not all(w in by_way for w in via_ways):
            warnings.append(f"{tag}: a via road is outside this area; skipped.")
            continue

        to_starts = {l.from_node for l in by_way[r["to_way"]]}
        found = []
        for fl in by_way[r["from_way"]]:
            if via_ways:
                path = _via_path(fl.to_node, via_ways, out_of, to_starts)
                if path is None:
                    continue
                end = path[-1].to_node
            else:
                if fl.to_node != r["via_node"]:
                    continue
                path, end = [], fl.to_node
            tl = [l for l in by_way[r["to_way"]] if l.from_node == end
                  and not (l.way_id == fl.way_id and l.seg == fl.seg)]
            tl = tl or [l for l in by_way[r["to_way"]] if l.from_node == end]  # U-turn onto the same road
            found.extend((fl, path, end, t) for t in tl)
        if len(found) > 1:
            warnings.append(f"{tag}: ambiguous, the from or to road runs through the via point, so the "
                            "approach or exit cannot be told apart; skipped.")
            continue
        if not found:
            warnings.append(f"{tag}: from and to roads do not meet at the via point in a drivable "
                            "direction; skipped.")
            continue

        fl, path, end, tl = found[0]
        tags = json.loads(r.get("tags") or "{}")
        exceptions = [v.strip() for v in tags.get("except", "").split(";") if v.strip()]
        if any(k.endswith(":conditional") for k in tags):
            warnings.append(f"{tag}: has a conditional (time or vehicle) part that is not modelled; "
                            "banned at all times.")
        via_ids = [l.link_id for l in path]
        via_node = None if via_ways else r["via_node"]
        if kind.startswith("no_"):
            bans.append(Ban(rid, kind, fl.link_id, via_node, via_ids, tl.link_id, exceptions))
        else:
            for other in out_of[end]:
                if other.link_id != tl.link_id:
                    bans.append(Ban(rid, kind, fl.link_id, via_node, via_ids, other.link_id, exceptions))
    return bans, warnings
