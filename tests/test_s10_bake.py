"""s10 bake: container, chunk grouping, polylines, height fields."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pune_twin import bake  # noqa: E402


def test_roundtrip_and_alignment():
    s = {"ids": np.arange(5, dtype=np.uint32), "flags": np.array([1, 2, 3], np.uint8),
         "xy": np.array([1.5, -2.5, 3.0], np.float32), "empty": np.zeros(0, np.float32)}
    data = bake.pack(s)
    back = bake.unpack(data)
    assert set(back) == set(s)
    for k in s:
        assert back[k].dtype == s[k].dtype and (back[k] == s[k]).all()
    entries = [bake.ENTRY.unpack_from(data, bake.HEADER.size + bake.ENTRY.size * i) for i in range(4)]
    assert all(e[3] % 8 == 0 for e in entries)


def test_unpack_rejects_malformed():
    good = bake.pack({"a": np.arange(4, dtype=np.uint32)})
    with pytest.raises(ValueError):
        bake.unpack(b"")
    with pytest.raises(ValueError):
        bake.unpack(b"XXXX" + good[4:])
    with pytest.raises(ValueError):
        bake.unpack(good[:-4])                                   # payload cut short
    with pytest.raises(ValueError):
        bake.unpack(good[:bake.HEADER.size + 5])                 # table cut short
    bad = bytearray(good)
    bad[bake.HEADER.size + 16:bake.HEADER.size + 24] = b"f64\0\0\0\0\0"
    with pytest.raises(ValueError):
        bake.unpack(bytes(bad))                                  # dtype not allowed
    huge = bytearray(good)
    huge[bake.HEADER.size + 24:bake.HEADER.size + 32] = (2 ** 62).to_bytes(8, "little")
    with pytest.raises(ValueError):
        bake.unpack(bytes(huge))                                 # count far past the file


def test_pack_rejects_bad_dtype_and_name():
    with pytest.raises(ValueError):
        bake.pack({"a": np.zeros(2, np.float64)})
    with pytest.raises(ValueError):
        bake.pack({"x" * 17: np.zeros(2, np.float32)})


def test_group_by_chunk():
    cx, cy = bake.chunk_ids(np.array([10.0, 600.0, 20.0, -5.0]), np.array([10.0, 10.0, 30.0, 10.0]), 500.0)
    g = bake.group_by_chunk(cx, cy)
    assert {k: sorted(v) for k, v in g.items()} == {(0, 0): [0, 2], (1, 0): [1], (-1, 0): [3]}
    assert bake.group_by_chunk(np.array([], np.int64), np.array([], np.int64)) == {}


def test_polylines_flat_storage_relative_to_origin():
    p = bake.polylines([np.array([[1000.0, 2000.0], [1010.0, 2005.0]]), np.array([[1020.0, 2000.0]])], (1000.0, 2000.0))
    assert p["start"].tolist() == [0, 2] and p["count"].tolist() == [2, 1]
    assert p["xy"].tolist() == [0.0, 0.0, 10.0, 5.0, 20.0, 0.0]
    e = bake.polylines([], (0.0, 0.0))
    assert len(e["start"]) == len(e["xy"]) == 0


def test_height_field_takes_max_per_cell():
    f = bake.height_field(np.array([4.0, 3.0, 499.0]), np.array([4.0, 2.0, 499.0]), np.array([10.0, 30.0, 7.0]), (0.0, 0.0), 500.0)
    assert f.shape == (51, 51) and f[0, 0] == 30.0 and f[50, 50] == 7.0 and f.sum() == 37.0


def test_i64_ids_roundtrip():
    a = np.array([13040407412737, -12807480115200], np.int64)
    assert (bake.unpack(bake.pack({"rd_id": a}))["rd_id"] == a).all()


def test_rank_orders_road_classes():
    from scripts import s10_bake
    assert s10_bake.rank("trunk") < s10_bake.rank("primary_link") < s10_bake.rank("tertiary") < s10_bake.rank("residential")
    assert s10_bake.rank("service") == 9 and s10_bake.rank("busway") == 9


def test_missing_inputs_exit_names_commands(monkeypatch, tmp_path):
    from pune_twin import config
    from scripts import s10_bake
    monkeypatch.setattr(config, "area_dir", lambda a: tmp_path)
    with pytest.raises(SystemExit) as e:
        s10_bake.main(["--area", "pilot"])
    assert "s07_terrain" in str(e.value)


def test_pilot_chunks_are_self_consistent():
    import json
    from pune_twin import config
    base = config.area_dir("pilot") / "bake"
    if not (base / "manifest.json").exists():
        pytest.skip("needs data/pilot/bake (run s10_bake --area pilot)")
    man = json.loads((base / "manifest.json").read_text())
    for tier in man["tiers"]:
        assert tier["chunks"], f"R{tier['tier']} has no chunks"
        for name in tier["chunks"][:20]:
            s = bake.unpack((base / f"r{tier['tier']}" / f"{name}.chk").read_bytes())
            assert len(s["ground"]) == bake.GRID_N ** 2
            for p in ("rd", "bd", "pd"):
                if f"{p}_start" in s:
                    assert (s[f"{p}_start"] + s[f"{p}_count"]).max() * 2 <= len(s[f"{p}_xy"])
                    assert np.abs(s[f"{p}_xy"]).max() < 3 * tier["size_m"]
    g = bake.unpack((base / "road_graph.bin").read_bytes())
    assert g["g_off"][-1] == len(g["g_to"]) and g["g_to"].max() < len(g["g_node_id"])
    pg = bake.unpack((base / "ped_graph.bin").read_bytes())
    assert pg["pg_off"][-1] == len(pg["pg_to"]) and len(pg["pg_to"]) % 2 == 0


def test_graph_bans_index_csr_positions_and_internal_links_kept():
    from scripts import s10_bake
    mk = lambda i, a, b: {"link_id": i, "from_node": a, "to_node": b, "length_ground_m": 10.0, "speed_kmh": 30, "lanes": 1}
    links = [mk(100, 2, 3), mk(101, 1, 2), mk(102, 2, 1)]             # file order differs from CSR order (by from node)
    t = {"all_links": links, "bans": [{"from_link": 101, "to_link": 100, "via_links": []}]}
    g = bake.unpack(s10_bake.road_graph(t))
    csr_link = g["g_link"].tolist()
    assert csr_link == [101, 100, 102] and csr_link[g["tb_from"][0]] == 101 and csr_link[g["tb_to"][0]] == 100


def test_motorway_ranks_with_trunk_and_ground_only_chunks_exist():
    from scripts import s10_bake
    assert s10_bake.rank("motorway_link") == 0
    f = {"rd": {"rank": np.zeros(0, int), "x": np.zeros(0), "y": np.zeros(0)},
         "bd": {"area": np.zeros(0), "x": np.zeros(0), "y": np.zeros(0)},
         "pd": {"x": np.zeros(0), "y": np.zeros(0)}, "ct": {"x": np.zeros(0), "y": np.zeros(0)}}
    assert set(s10_bake.select(2, 2000.0, f, (0.0, 0.0, 3000.0, 1000.0))) == {(0, 0), (1, 0)}


def test_pilot_transit_bin_is_consistent():
    import json
    from pune_twin import config
    base = config.area_dir("pilot") / "bake"
    if not (base / "transit.bin").exists():
        pytest.skip("needs data/pilot/bake/transit.bin (run s08_transit then s10_bake)")
    s = bake.unpack((base / "transit.bin").read_bytes())
    meta = json.loads((base / "manifest.json").read_text())["transit"]
    assert len(s["tr_stop_link"]) == len(meta["stops"]) and len(s["tr_stop_xy"]) == 2 * len(meta["stops"])
    assert s["tr_pat_off"][-1] == len(s["tr_pat_link"]) and len(s["tr_pat_off"]) == len(meta["patterns"]) + 1
    assert s["tr_st_off"][-1] == len(s["tr_st_stop"]) and len(s["tr_st_off"]) == len(s["tr_trip_pat"]) + 1
    assert s["tr_st_stop"].max() < len(meta["stops"]) and s["tr_trip_pat"].max() < len(meta["patterns"])
    assert s["tr_trip_route"].max() < len(meta["routes"]) and (np.diff(s["tr_st_off"].astype(np.int64)) >= 0).all()


def test_signals_bin_phases_and_approaches(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from scripts import s10_bake
    d = tmp_path / "control"
    d.mkdir()
    pq.write_table(pa.table({"controller_id": [20, 10], "src": ["osm", "inferred"], "cycle_s": [90, 120]}), d / "signals.parquet")
    pq.write_table(pa.table({"controller_id": [10, 10, 20], "phase": [2, 1, 1], "start_s": [60, 0, 0], "green_s": [50, 55, 80],
                             "amber_s": [3, 3, 3], "all_red_s": [2, 2, 2],
                             "approach_links": [[7, 8], [5], [9]], "src": ["default"] * 3}), d / "signal_phases.parquet")
    s = bake.unpack(s10_bake.signals_bin(tmp_path))
    assert s["sg_id"].tolist() == [10, 20] and s["sg_inferred"].tolist() == [1, 0]     # sorted by controller id
    assert s["sg_ph_off"].tolist() == [0, 2, 3] and s["sg_ph_start"].tolist() == [0, 60, 0]   # phases sorted by number
    assert s["sg_ap_off"].tolist() == [0, 1, 3, 4] and s["sg_ap_link"].tolist() == [5, 7, 8, 9]
    assert s10_bake.signals_bin(tmp_path / "nothing") is None
