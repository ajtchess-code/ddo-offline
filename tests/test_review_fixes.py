"""Regression tests for the bugs found in the 2026-12-03 review of DDO Offline and the capture tool."""

from __future__ import annotations

import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

from ddo_offline.ddo_world_flow import parse_physics_75
from ddo_offline.world_combat import build_physics_ack_75_sub_object

# Real live replies (2026-12-03 capture) whose position block isn't the plain dungeon room:
# position flags 0x1f with 3 extra bytes, 0x3c with 1, and the Hall of Heroes' 0 with 2.
REAL_ODD_LAYOUTS = [
    "0000060000001f021c011f00030043c954c2d5a89a418e4aa9c3400110010000000800000001040c04000000ffff7fff",
    "0000ee1500009f0332cd3c00d168a8400fa8a342526e8443400610010000000800000001040304000000ffff7fff",
    "00000000000000000000005900" + "3c555d43425bb24292e50ac3801b10010000000800000001040804000000ffff7fff",
]


class TestPhysicsLayouts(unittest.TestCase):
    def test_odd_position_blocks_parse_and_rebuild_byte_for_byte(self) -> None:
        for hexbody in REAL_ODD_LAYOUTS:
            body = bytes.fromhex(hexbody)
            ph = parse_physics_75(body)
            self.assertEqual(ph["trailer"][:2], b"\x10\x01", hexbody)
            self.assertEqual(len(ph["trailer"]), 20)
            self.assertLess(max(abs(ph["x"]), abs(ph["y"]), abs(ph["z"])), 2000)
            built = build_physics_ack_75_sub_object(
                seq_0340_05=1, client_tick=ph["tick"], cell_id=ph["landblock"], x=ph["x"], y=ph["y"], z=ph["z"],
                yaw_byte=ph["yaw"], pos_flags=ph["pos_flags"], room=ph["room"], contact=ph["contact"],
                ground_trailer=ph["trailer"], pos_extra=ph["pos_extra"],
            )
            self.assertEqual(built[8:], body)

    def test_hall_of_heroes_zone_now_has_its_standing_reply(self) -> None:
        from ddo_offline.ddo_world_flow import inspect_zone_stream_state

        info = inspect_zone_stream_state("hall_of_heroes_eberron")
        self.assertEqual(len(info["pos_extra"]), 2)
        self.assertIsNotNone(info["ground_trailer"])
        self.assertLess(abs(info["x"]), 2000)


class TestCoopFixes(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "host.db"
        from tests.test_coop import _roster_db

        _roster_db(self.db, [("e014080000002a02", "DDO_OFFLINE_SUB", "Hostie", 5)])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _host(self, name: str):
        from ddo_offline import coop
        from ddo_offline.config import OfflineConfig

        return coop.CoopHost(OfflineConfig(account_name="Alpha"), self.db, verify=lambda t: name)

    def test_a_guest_named_like_the_hosts_save_cannot_replace_it(self) -> None:
        from ddo_offline import coop, server_settings as ss

        for name in ("DDO_OFFLINE_SUB", "ddo_offline_sub", "offline_hero"):
            with self.assertRaises(coop.CoopError):
                self._host(name).join("203.0.113.9", "t" * 32, {"version": 1, "characters": []})
            self.assertFalse(coop.valid_account_name(name))
        [mine] = ss.list_characters("DDO_OFFLINE_SUB", self.db)
        self.assertEqual(mine["name"], "Hostie")

    def test_two_guests_behind_one_router_can_both_log_in(self) -> None:
        host = self._host("Bravo")
        host.join("203.0.113.9", "t" * 32, {"version": 1, "characters": []})
        host.verify = lambda t: "Charlie"
        joined = host.join("203.0.113.9", "u" * 32, {"version": 1, "characters": []})
        self.assertTrue(host.is_allowed("203.0.113.9", "Bravo"))
        self.assertTrue(host.is_allowed("203.0.113.9", "charlie"))
        host.leave(joined["secret"])
        self.assertTrue(host.is_allowed("203.0.113.9", "Bravo"))
        self.assertFalse(host.is_allowed("203.0.113.9", "Charlie"))

    def test_coming_home_keeps_a_copy_of_the_save_first(self) -> None:
        from ddo_offline import coop

        coop.restore_home_bundle({"characters": []}, {}, "DDO_OFFLINE_SUB", self.db)
        backup = self.db.with_name("host.before-coop.db")
        self.assertTrue(backup.exists())
        conn = sqlite3.connect(str(backup))
        self.assertEqual(conn.execute("SELECT name FROM offline_roster").fetchone()[0], "Hostie")
        conn.close()


class TestSessionBinding(unittest.TestCase):
    def test_a_packet_from_another_address_cannot_use_a_session_id(self) -> None:
        from ddo_offline.turbine_protocol import TurbineHandshakeHandler

        h = TurbineHandshakeHandler(quiet=True)
        s = h._allocate_session("world", ("127.0.0.1", 50000), "DDO_OFFLINE_SUB", "", "")
        self.assertIs(h._session_for("world", s.session_id, ("127.0.0.1", 50000)), s)
        self.assertIsNone(h._session_for("world", s.session_id, ("203.0.113.9", 40000)))


class TestCaptureToolFixes(unittest.TestCase):
    def test_trimmed_utf16_client_log_stays_readable(self) -> None:
        from ddo_offline import capture_quality as cq

        with tempfile.TemporaryDirectory() as td:
            install = Path(td) / "ddo"
            install.mkdir()
            line = "045046162.315: 0x05000440: error: something broke\r\n"
            (install / "dndclient64.log").write_bytes(b"\xff\xfe" + (line * 400).encode("utf-16-le"))
            old = cq.CLIENT_LOG_MAX_BYTES
            cq.CLIENT_LOG_MAX_BYTES = 1001  # odd, so the cut lands mid-character without the fix
            try:
                out = cq.copy_client_log(install, 0, Path(td), lambda s: s)
            finally:
                cq.CLIENT_LOG_MAX_BYTES = old
            text = out.read_text(encoding="utf-8")
        self.assertIn("something broke", text)
        self.assertNotIn("\x00", text)

    def test_readme_is_uploaded_after_the_packets(self) -> None:
        from ddo_offline.capture_tool import GitHubUploader

        order: list[str] = []
        up = GitHubUploader("tok")
        up.put_file = lambda owner, repo, path, content, message: order.append(path.rsplit("/", 1)[1])  # type: ignore[assignment]
        with tempfile.TemporaryDirectory() as td:
            sess = Path(td) / "s"
            sess.mkdir()
            for name in ("README.md", "client_log.txt", "packets.part01.jsonl.gz"):
                (sess / name).write_bytes(b"x")
            up.upload_session("o", "r", sess, progress=lambda m: None)
        self.assertEqual(order[-1], "README.md")

    def test_session_readme_names_zones_by_what_was_seen_on_each_port(self) -> None:
        from ddo_offline.capture_decode import DecodeStats
        from ddo_offline.capture_tool import summarize

        stats = DecodeStats(datagrams=10, zones={9032: 7, 9021: 3})
        text = summarize("t", Path("live.pcapng"), stats, [{"t": 1.0, "port": 9032}], "",
                         zones=[{"name": "The Grotto", "key": "the_grotto", "port": 9032, "t0": 0, "t1": 60}])
        self.assertIn("| 9032 | The Grotto |", text)
        self.assertIn("| 9021 |  |", text)


# Real object move updates (2026-12-03 live capture) from an area whose landblocks end in 1f / 9f.
REAL_ODD_MOVES = [
    "00044d8eada0bc7a8541001f021c011f0003004c5062c1a1318f4198b9a2c30000",
    "000402ace713aa798541009f0331cdb000b74dff42d1deae42d70a84430000",
    "000475690f95ce7a8541009f0331cd3c00f766c142687cbc42890986430000",
]


class TestObjectPositions(unittest.TestCase):
    def test_position_block_length_follows_the_landblock(self) -> None:
        from ddo_offline.ddo_world_flow import position_extra_len

        self.assertEqual([position_extra_len(lb) for lb in (0x9C8B67DF, 0x01E3A45F, 0xCD31039F, 0x011C021F)], [0, 2, 1, 3])

    def test_object_moves_in_odd_areas_have_real_positions(self) -> None:
        from ddo_offline.ddo_world_flow import parse_entity_53

        for hexbody in REAL_ODD_MOVES:
            mv = parse_entity_53(bytes.fromhex(hexbody))
            self.assertTrue(all(abs(mv[k]) < 1000 for k in "xyz"), hexbody)
            self.assertGreater(abs(mv["x"]) + abs(mv["y"]), 5)
        self.assertAlmostEqual(parse_entity_53(bytes.fromhex(REAL_ODD_MOVES[1]))["z"], 264.1, delta=0.2)

    def test_dungeon_objects_have_positions_in_the_catalog(self) -> None:
        import gzip
        import json

        cat = json.load(gzip.open(Path(__file__).resolve().parent.parent / "data" / "zone_catalog.json.gz", "rt"))
        hall = [s for s in cat["zone_spawns"] if s["zone_slug"] == "hall_of_heroes_eberron" and s["name"] == "Mail Boxes"]
        self.assertTrue(hall and hall[0]["x"] != 0.0)

    def test_unknown_positions_never_send_monsters_to_the_zone_origin(self) -> None:
        from ddo_offline.world_combat import LiveZoneCombatState
        from ddo_offline.zone_importer import _ensure_zone_tables

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "z.db"
            conn = sqlite3.connect(str(db))
            _ensure_zone_tables(conn)
            from ddo_offline.ddo_world_flow import catalog_zone_slug

            st = LiveZoneCombatState.create_for_zone("the_grotto", "Hero")
            conn.execute("INSERT INTO zone_spawns (zone_slug, entity_iid, entity_did, name, cell_id, x, y, z) "
                         "VALUES (?, '0102030405060708', 1, 'Sahuagin', 0, 0, 0, 0)", (catalog_zone_slug(st.zone_slug),))
            conn.commit()
            conn.close()
            st.spawn_pos.clear()
            st.load_zone_spawns(db_path=db)
        self.assertNotIn(bytes.fromhex("0102030405060708"), st.spawn_pos)
        self.assertIn(bytes.fromhex("0102030405060708"), st.spawn_names)

    def test_existing_installs_get_missing_positions_from_a_newer_catalog(self) -> None:
        import gzip
        import json

        from ddo_offline.zone_importer import seed_zone_catalog_if_empty

        def catalog(path: Path, x: float) -> None:
            data = {
                "imported_zones": [{"slug": "z", "name": "Z", "source_port": 1, "packet_count": 1, "spawn_count": 1,
                                    "stream_file": "z", "spawn_x": 0, "spawn_y": 0, "spawn_z": 0}],
                "zone_portals": [],
                "zone_spawns": [{"zone_slug": "z", "entity_iid": "aa", "entity_did": 1, "name": "", "cell_id": 0,
                                 "x": x, "y": 2.0 if x else 0.0, "z": 3.0 if x else 0.0}],
            }
            with gzip.open(path, "wt") as fh:
                json.dump(data, fh)

        with tempfile.TemporaryDirectory() as td:
            db, old, new = Path(td) / "d.db", Path(td) / "old.json.gz", Path(td) / "new.json.gz"
            catalog(old, 0.0)
            catalog(new, 5.0)
            seed_zone_catalog_if_empty(db_path=db, seed_path=old)
            seed_zone_catalog_if_empty(db_path=db, seed_path=new)
            conn = sqlite3.connect(str(db))
            row = conn.execute("SELECT x, y, z FROM zone_spawns").fetchone()
            conn.close()
        self.assertEqual(row, (5.0, 2.0, 3.0))


if __name__ == "__main__":
    unittest.main()
