"""Co-Op: other players' avatars and movement, per-account settings, and save bundles."""

from __future__ import annotations

import sqlite3
import struct
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from ddo_offline.coop_world import coop_tick, relay_say_chat
from ddo_offline.ddo_world_flow import PendingZoneTransfer, parse_entity_53
from ddo_offline.turbine_protocol import TurbineSession
from ddo_offline.world_combat import LiveZoneCombatState


def _player(sid: int, iid_lo: int, name: str, zone: str = "the_harbor", host: str = "127.0.0.1") -> TurbineSession:
    s = TurbineSession(channel="zone", endpoint=(host, 4000 + sid), session_id=sid)
    s.zone_transfer = PendingZoneTransfer(
        handoff_token=bytes(8),
        char_iid=struct.pack("<I", iid_lo) + b"\x00\x00\x2a\x02",
        char_name=name,
        entity_did=0x70000212,
        gender_enum=0x1000,
        subscription=name.lower(),
        zone_slug=zone,
    )
    s.combat_state = LiveZoneCombatState.create_for_zone(zone, name)
    s.zone_spawn_done = True
    return s


def _subs(packets: list[bytes]) -> list[tuple[bytes, bytes]]:
    from ddo_offline.ddo_world_flow import split_world_packet

    out = []
    for pkt in packets:
        pieces, _ = split_world_packet(pkt[4:8], pkt[20:])
        out.extend(pieces)
    return out


def _creations(pieces, iid):
    """Reassembled `80 83` creations addressed to `iid` (single `04 00` or `04 10` fragments)."""
    frags: dict[int, bytes] = {}
    out = []
    for h, d in pieces:
        if h[:2] == b"\x04\x00" and h[6:14] == iid and h[14:16] == b"\x80\x83":
            out.append((struct.unpack_from("<H", h, 2)[0], d))
        elif h[:2] == b"\x04\x10" and h[8:16] == iid:
            frags[h[6]] = d
            if len(frags) == h[7]:
                out.append((struct.unpack_from("<H", h, 2)[0], b"".join(frags[i] for i in range(h[7]))))
                frags = {}
    return out


class TestCoopWorld(unittest.TestCase):
    def test_players_in_the_same_zone_see_each_other_move(self):
        a = _player(1, 0x1408E0, "Alpha")
        b = _player(2, 0x1508E0, "Bravo")
        b.combat_state.pos_x, b.combat_state.pos_y = 12.5, -3.25
        out = coop_tick([a, b], now=100.0)
        self.assertEqual({o[1] for o in out}, {a.endpoint, b.endpoint})
        iid_b = b.zone_transfer.char_iid
        to_a = _subs([o[2] for o in out if o[1] == a.endpoint])
        [(channel, body)] = _creations(to_a, iid_b)
        # Live's other-player layout: header, 0x73 + length, `00 <count> <props>`, equipment section.
        self.assertEqual(body[:5], bytes.fromhex("000480810d"))
        self.assertEqual(struct.unpack_from("<I", body, 9)[0], 0x70000212)
        self.assertEqual(body[21], 0x73)
        inner = struct.unpack_from("<I", body, 22)[0]
        self.assertEqual(body[26], 0x00)
        self.assertEqual(body[26 + inner :], bytes.fromhex("7402000000000000020e15"))
        self.assertIn("Bravo".encode("utf-16-le"), body)
        moves = [d for h, d in to_a if h[:3] == b"\x03\x00\x02" and h[5:13] == iid_b]
        self.assertAlmostEqual(parse_entity_53(moves[0])["x"], 12.5)

        # Nothing new when nobody moved; a move is relayed.
        self.assertEqual(coop_tick([a, b], now=100.2), [])
        b.combat_state.pos_x = 20.0
        out = coop_tick([a, b], now=100.4)
        self.assertEqual([o[1] for o in out], [a.endpoint])

    def test_template_has_no_personal_properties(self):
        import json

        from ddo_offline.ddo_world_flow import DEFAULT_DATA_DIR

        tpl = json.loads((DEFAULT_DATA_DIR / "coop_player_template.json").read_text(encoding="utf-8"))
        names = [p[1] for p in tpl["props"]]
        for bad in ("Name", "Name_Qualified", "Character_IID", "Currency_TotalValue", "Communication_TradeChatRoomID"):
            self.assertNotIn(bad, names)
        self.assertFalse([p for p in tpl["props"] if p[2] in ("InstanceID", "String", "StringInfo")])
        self.assertEqual(tpl["header"][18:26], "00000000", "entity DID is filled in per guest")

    def test_move_update_decodes_with_live_format(self):
        a = _player(1, 0x1408E0, "Alpha")
        b = _player(2, 0x1508E0, "Bravo")
        b.combat_state.pos_x, b.combat_state.pos_y, b.combat_state.pos_z = 1.5, 2.5, 3.5
        from ddo_offline.coop_world import build_other_player_move

        sub = build_other_player_move(a.combat_state, b.combat_state, b.zone_transfer.char_iid)
        n = struct.unpack_from("<H", sub, 14)[0]
        info = parse_entity_53(sub[16 : 16 + n])
        self.assertAlmostEqual(info["x"], 1.5)
        self.assertAlmostEqual(info["z"], 3.5)

    def test_leaving_removes_the_player_and_returning_recreates_on_a_new_channel(self):
        a = _player(1, 0x1408E0, "Alpha", zone="the_harbor")
        b = _player(2, 0x1508E0, "Bravo", zone="the_harbor")
        first = _creations(_subs([o[2] for o in coop_tick([a, b], now=1.0) if o[1] == a.endpoint]), b.zone_transfer.char_iid)
        self.assertEqual(first[0][0], 1)
        b.zone_transfer.zone_slug = "the_marketplace"
        out = coop_tick([a, b], now=1.1)
        self.assertEqual(sorted(o[1] for o in out), sorted([a.endpoint, b.endpoint]))
        to_a = _subs([o[2] for o in out if o[1] == a.endpoint])
        self.assertEqual([(h[:6], h[6:14], h[14], d) for h, d in to_a],
                         [(b"\x04\x04\x01\x00\x01\x00", b.zone_transfer.char_iid, 0x6C, b"\x00")])
        self.assertEqual(coop_tick([a, b], now=1.15), [])
        b.zone_transfer.zone_slug = "the_harbor"
        again = _creations(_subs([o[2] for o in coop_tick([a, b], now=1.2) if o[1] == a.endpoint]), b.zone_transfer.char_iid)
        self.assertEqual(again[0][0], 2, "re-created on the next channel, like live")

    def test_say_chat_reaches_players_in_the_same_zone(self):
        a = _player(1, 0x1408E0, "Alpha")
        b = _player(2, 0x1508E0, "Bravo")
        c = _player(3, 0x1608E0, "Charlie", zone="the_marketplace")
        out = relay_say_chat([a, b, c], a, "hello there")
        self.assertEqual([o[1] for o in out], [b.endpoint])
        self.assertIn("Alpha".encode("utf-16-le"), out[0][2])


class TestAccountSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "save.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_account_keeps_its_own_rates(self):
        from ddo_offline import server_settings as ss

        self.assertFalse(self.db.exists())
        self.assertEqual(ss.get_settings("alpha", self.db)["xp_rate"], 1.0)
        self.assertFalse(self.db.exists(), "reading settings must not create a save database")
        ss.save_settings("alpha", {"xp_rate": 5}, self.db)
        ss.save_settings("bravo", {"xp_rate": 0.5, "vip": False}, self.db)
        self.assertEqual(ss.scaled_xp("alpha", 100, self.db), 500)
        self.assertEqual(ss.scaled_xp("bravo", 100, self.db), 50)
        self.assertEqual(ss.scaled_xp("ALPHA", 100, self.db), 500)
        self.assertEqual(ss.account_type("bravo", self.db), ss.ACCOUNT_TYPE_FREE)
        self.assertEqual(ss.account_type("alpha", self.db), ss.ACCOUNT_TYPE_VIP)
        with self.assertRaises(ValueError):
            ss.save_settings("alpha", {"xp_rate": "fast"}, self.db)
        self.assertEqual(ss.save_settings("alpha", {"xp_rate": 1e9}, self.db)["xp_rate"], ss.XP_RATE_MAX)

    def test_switched_off_entitlements_leave_the_billing_roles(self):
        from ddo_offline import server_settings as ss
        from ddo_offline.ddo_login_flow import DEFAULT_ALL_UNLOCKED_BILLING_ROLES_WIRE as wire

        values = ss.decode_billing_roles_wire(wire)
        self.assertEqual(ss.encode_billing_roles_wire(values), wire)
        ss.save_settings("alpha", {"disabled_entitlements": [values[3], values[10]]}, self.db)
        left = ss.decode_billing_roles_wire(ss.apply_entitlement_settings(wire, "alpha", self.db))
        self.assertEqual(set(values) - set(left), {values[3], values[10]})
        self.assertEqual(ss.apply_entitlement_settings(wire, "bravo", self.db), wire)

    def test_store_points_are_only_charged_when_enabled(self):
        from ddo_offline import server_settings as ss

        self.assertEqual(ss.spend_points("alpha", 500, self.db), (True, 0))
        ss.save_settings("alpha", {"ddo_points": 600, "store_charges_points": True}, self.db)
        self.assertEqual(ss.spend_points("alpha", 500, self.db), (True, 100))
        self.assertEqual(ss.spend_points("alpha", 500, self.db), (False, 100))

    def test_panel_edits_characters_and_past_lives(self):
        from ddo_offline import server_settings as ss
        from ddo_offline.ddo_login_flow import _ensure_roster_table

        conn = sqlite3.connect(str(self.db))
        _ensure_roster_table(conn)
        conn.execute(
            "INSERT INTO offline_roster(char_iid_hex, subscription, name, species_enum, gender_enum, entity_did, class_did, class_name, level, stats_json, roster_34_blob) "
            "VALUES('e014080000002a02','alpha','Hero',1,1,1,1,'Fighter',7,'{\"xp\": 9000, \"gold\": 5}',x'00')"
        )
        conn.commit()
        conn.close()
        [c] = ss.list_characters("alpha", self.db)
        self.assertEqual((c["level"], c["xp"], c["gold"]), (7, 9000, 5))
        c = ss.update_character(
            "alpha",
            c["iid"],
            {"level": 3, "past_lives": {"heroic": {"Fighter": 5, "Nonsense": 2}, "racial": {"Elf": 1}}},
            self.db,
        )
        self.assertEqual(c["level"], 3)
        self.assertEqual(c["past_lives"], {"heroic": {"Fighter": 3}, "racial": {"Elf": 1}})
        with self.assertRaises(ValueError):
            ss.update_character("bravo", c["iid"], {"level": 2}, self.db)


if __name__ == "__main__":
    unittest.main()


def _roster_db(path: Path, rows: list[tuple[str, str, str, int]]) -> None:
    from ddo_offline.ddo_login_flow import _ensure_roster_table

    conn = sqlite3.connect(str(path))
    _ensure_roster_table(conn)
    for iid, sub, name, level in rows:
        blob = b"\x00" + bytes.fromhex(iid) + name.encode()
        conn.execute(
            "INSERT INTO offline_roster(char_iid_hex, subscription, name, species_enum, gender_enum, entity_did, class_did, class_name, level, stats_json, roster_34_blob) "
            "VALUES(?,?,?,1,1,1,1,'Fighter',?,'{}',?)",
            (iid, sub, name, level, blob),
        )
    conn.commit()
    conn.close()


class TestCoopHosting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.host_db = root / "host.db"
        self.guest_db = root / "guest.db"
        # Both installs made their first character with the same instance id.
        _roster_db(self.host_db, [("e014080000002a02", "DDO_OFFLINE_SUB", "Hostie", 5)])
        _roster_db(self.guest_db, [("e014080000002a02", "DDO_OFFLINE_SUB", "Guesty", 3)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_guest_characters_travel_to_the_host_and_back(self):
        import json
        import urllib.request

        from ddo_offline import coop, server_settings as ss
        from ddo_offline.config import OfflineConfig

        ss.save_settings("DDO_OFFLINE_SUB", {"xp_rate": 3}, self.guest_db)
        tickets = {"t" * 32: "Bravo"}
        cfg = OfflineConfig(account_name="Alpha")
        host = coop.CoopHost(cfg, self.host_db, verify=lambda t: tickets.pop(t, ""), port=0, bind="127.0.0.1")
        host.port = 0
        host.start()
        try:
            port = host._httpd.server_address[1]

            def post(path, payload):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(payload).encode(), method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read())

            bundle = coop.export_bundle("DDO_OFFLINE_SUB", self.guest_db)
            self.assertEqual(post("/coop/join", {"ticket": "x" * 32, "bundle": bundle})[0], 403)
            self.assertFalse(host.is_allowed("127.0.0.1", "Bravo"))
            code, joined = post("/coop/join", {"ticket": "t" * 32, "bundle": bundle})
            self.assertEqual(code, 200, joined)
            self.assertTrue(host.is_allowed("127.0.0.1", "bravo"))
            self.assertFalse(host.is_allowed("127.0.0.1", "Alpha"))
            # Tickets are single use.
            self.assertEqual(post("/coop/join", {"ticket": "t" * 32, "bundle": bundle})[0], 403)

            # On the host the guest's character got its own id; the host's own character is untouched.
            [mine] = ss.list_characters("DDO_OFFLINE_SUB", self.host_db)
            [theirs] = ss.list_characters("Bravo", self.host_db)
            self.assertEqual((mine["iid"], mine["name"]), ("e014080000002a02", "Hostie"))
            self.assertNotEqual(theirs["iid"], "e014080000002a02")
            self.assertEqual(ss.get_settings("Bravo", self.host_db)["xp_rate"], 3)

            # The guest levels up on the host, then leaves and takes the character home.
            ss.update_character("Bravo", theirs["iid"], {"level": 9, "xp": 12345}, self.host_db)
            code, back = post("/coop/leave", {"secret": joined["secret"]})
            self.assertEqual(code, 200)
            self.assertFalse(host.is_allowed("127.0.0.1", "Bravo"))
            coop.restore_home_bundle(back, back["mapping"], "DDO_OFFLINE_SUB", self.guest_db)
            [home] = ss.list_characters("DDO_OFFLINE_SUB", self.guest_db)
            self.assertEqual((home["iid"], home["name"], home["level"], home["xp"]), ("e014080000002a02", "Guesty", 9, 12345))
            conn = sqlite3.connect(str(self.guest_db))
            blob = conn.execute("SELECT roster_34_blob FROM offline_roster").fetchone()[0]
            conn.close()
            self.assertEqual(blob[1:9].hex(), "e014080000002a02")
        finally:
            host.stop()

    def test_character_state_travels_both_directions_with_remapped_ids(self):
        from ddo_offline import coop, ddo_login_flow as saves
        from ddo_offline.config import OfflineConfig

        home_id = bytes.fromhex("e014080000002a02")
        host = coop.CoopHost(OfflineConfig(account_name="Alpha"), self.host_db, verify=lambda _: "Bravo")
        item = {"item_iid": b"item-id!", "item_did": 7, "name": "Potion", "slot_id": 30, "price": 5}
        saves.save_character_inventory(home_id, [item], self.guest_db)
        saves.add_bank_item(home_id, 8, "Gem", db_path=self.guest_db)
        saves.add_bank_item(home_id, 9, "Host gem", db_path=self.host_db)
        saves.save_character_enhancements(home_id, {10: 1}, self.guest_db)
        saves.save_character_quest(home_id, 11, 1, db_path=self.guest_db)
        home = coop.export_bundle("DDO_OFFLINE_SUB", self.guest_db)
        joined = host.join("127.0.0.1", "t" * 32, home)
        [guest] = coop.export_bundle("Bravo", self.host_db)["characters"]
        host_id = bytes.fromhex(guest["char_iid_hex"])
        self.assertNotEqual(host_id, home_id)
        self.assertEqual(guest["state"], home["characters"][0]["state"])

        saves.save_character_inventory(host_id, [], self.host_db)
        saves.add_bank_item(host_id, 12, "Co-Op loot", db_path=self.host_db)
        saves.save_character_enhancements(host_id, {10: 2}, self.host_db)
        saves.save_character_quest(host_id, 11, 3, completions=1, reward_claimed=1, db_path=self.host_db)
        back = host.leave(joined["secret"])
        self.assertEqual(coop.restore_home_bundle(back, back["mapping"], "DDO_OFFLINE_SUB", self.guest_db), 1)
        self.assertEqual(saves.load_character_inventory(home_id, self.guest_db), [])
        self.assertEqual([r["name"] for r in saves.load_bank_items(home_id, self.guest_db)], ["Gem", "Co-Op loot"])
        self.assertEqual(saves.load_character_enhancements(home_id, self.guest_db), {10: 2})
        self.assertEqual(saves.load_character_quests(home_id, self.guest_db)[11]["reward_claimed"], 1)
        self.assertEqual([r["name"] for r in saves.load_bank_items(home_id, self.host_db)], ["Host gem"])

    def test_legacy_bundle_keeps_existing_character_state(self):
        from ddo_offline import coop, ddo_login_flow as saves

        home_id = bytes.fromhex("e014080000002a02")
        saves.add_bank_item(home_id, 8, "Gem", db_path=self.guest_db)
        old_bundle = coop.export_bundle("DDO_OFFLINE_SUB", self.guest_db)
        del old_bundle["characters"][0]["state"]
        coop.restore_home_bundle(old_bundle, {}, "DDO_OFFLINE_SUB", self.guest_db)
        self.assertEqual([r["name"] for r in saves.load_bank_items(home_id, self.guest_db)], ["Gem"])

    def test_leave_can_retry_after_export_failure_or_lost_response(self):
        from ddo_offline import coop
        from ddo_offline.config import OfflineConfig

        host = coop.CoopHost(OfflineConfig(account_name="Alpha"), self.host_db, verify=lambda _: "Bravo")
        home = coop.export_bundle("DDO_OFFLINE_SUB", self.guest_db)
        ip = "127.0.0.1"
        joined = host.join(ip, "t" * 32, home)
        with patch.object(coop, "export_bundle", side_effect=sqlite3.OperationalError("temporary failure")):
            with self.assertRaisesRegex(coop.CoopError, "Try leaving again"):
                host.leave(joined["secret"])
        self.assertTrue(host.is_allowed(ip, "Bravo"))
        bundle = host.leave(joined["secret"])
        self.assertFalse(host.is_allowed(ip, "Bravo"))
        with patch.object(coop, "export_bundle", side_effect=AssertionError("must reuse the snapshot")):
            self.assertEqual(host.leave(joined["secret"]), bundle)

    def test_logins_from_other_pcs_need_a_join(self):
        from ddo_offline.turbine_protocol import TurbineHandshakeHandler

        h = TurbineHandshakeHandler(quiet=True)
        self.assertTrue(h.coop_admits(("127.0.0.1", 5000), "anyone"))
        self.assertFalse(h.coop_admits(("203.0.113.9", 5000), "Bravo"))
        h.coop_gate = lambda ip, acct: (ip, acct.lower()) == ("203.0.113.9", "bravo")
        self.assertTrue(h.coop_admits(("203.0.113.9", 5000), "Bravo"))
        self.assertFalse(h.coop_admits(("203.0.113.9", 5000), "DDO_OFFLINE_SUB"))

    def test_guests_are_sent_to_an_address_they_can_reach(self):
        from ddo_offline.turbine_protocol import TurbineHandshakeHandler

        h = TurbineHandshakeHandler(quiet=True, coop_lan_ip="192.168.1.20", coop_public_ip="198.51.100.7")
        self.assertEqual(h.zone_ip_for(TurbineSession(channel="world", endpoint=("127.0.0.1", 1), session_id=1)), "127.0.0.1")
        self.assertEqual(h.zone_ip_for(TurbineSession(channel="world", endpoint=("192.168.1.30", 1), session_id=2)), "192.168.1.20")
        self.assertEqual(h.zone_ip_for(TurbineSession(channel="world", endpoint=("8.8.4.4", 1), session_id=3)), "198.51.100.7")


class TestPanelApi(unittest.TestCase):
    def test_panel_page_and_api_through_the_web_router(self):
        import json

        from ddo_offline.web_ui import OfflineWebRouter

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "save.db"
            _roster_db(db, [("e014080000002a02", "DDO_OFFLINE_SUB", "Hero", 4)])
            r = OfflineWebRouter(db_path=db, world_name="Test", panel_account="DDO_OFFLINE_SUB")
            code, ctype, html = r.handle_get("/panel")
            self.assertEqual(code, 200)
            self.assertIn("Past Lives", html)
            code, _, body = r.handle_get("/api/panel/state")
            state = json.loads(body)
            self.assertEqual([c["name"] for c in state["characters"]], ["Hero"])
            self.assertIn("Fighter", state["past_life_options"]["heroic"])
            code, _, body = r.handle_post("/api/panel/settings", json.dumps({"changes": {"xp_rate": 4, "ddo_points": 100, "store_charges_points": True}}).encode())
            self.assertEqual(json.loads(body)["settings"]["xp_rate"], 4)
            code, _, body = r.handle_post("/api/panel/character", json.dumps({"iid": "e014080000002a02", "changes": {"level": 12}}).encode())
            self.assertEqual(json.loads(body)["character"]["level"], 12)
            code, _, body = r.handle_post("/api/panel/character", json.dumps({"iid": "nope", "changes": {}}).encode())
            self.assertEqual(code, 400)
            # The store now charges real prices against the balance (100 DP is not enough).
            code, _, body = r.handle_post("/api/store/buy", json.dumps({"item_id": "supreme_tome_8"}).encode())
            self.assertEqual(code, 402, body)


class TestPanelIcons(unittest.TestCase):
    def test_icons_come_from_the_record_named_by_the_feat(self):
        from unittest import mock

        from ddo_offline import panel_icons
        from ddo_offline.dat_reader import DatFileEntry

        table = 0x25000ABC
        strings = [(table, 0x11, "Past Life: Fighter"), (table, 0x12, "Fighter"), (table, 0x13, "Racial Past Life: Elf")]
        ref = lambda tok: b"\x00" + struct.pack("<II", tok, table) + b"\x00"
        records = {
            # Fighter class: name first, a 32x32 icon and a 105x105 store-size picture.
            0x79000001: b"\x01\x00\x00\x79\x01\x02" + ref(0x12) + struct.pack("<I", 0x41000105) + struct.pack("<I", 0x41000032),
            # The Past Life feat, and an unrelated record that only mentions it late with a bigger icon.
            0x79000002: b"\x02\x00\x00\x79" + ref(0x11) + struct.pack("<I", 0x41000020),
            0x79000003: b"\x03\x00\x00\x79" + b"\x00" * 300 + ref(0x11) + struct.pack("<I", 0x41000064),
            0x79000004: b"\x04\x00\x00\x79" + ref(0x13),  # no icon at all
        }
        sizes = {0x41000105: 105, 0x41000032: 32, 0x41000020: 32, 0x41000064: 64}

        class FakeArchive:
            def __init__(self, path):
                self.surface = str(path).endswith("client_surface.dat")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def iter_entries(self):
                return [DatFileEntry(did=d, offset=0, size=len(r)) for d, r in records.items()]

            def find_entry(self, did):
                return DatFileEntry(did=did, offset=0, size=24) if did in sizes else None

            def read_entry_data(self, entry, decompress=True):
                if self.surface:
                    n = sizes[entry.did]
                    return struct.pack("<IIIIII", entry.did, 0, n, n, 21, 0)
                return records[entry.did]

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "save.db"
            conn = sqlite3.connect(str(db))
            conn.execute("CREATE TABLE localized_strings (table_did INTEGER, token_id INTEGER, text TEXT)")
            conn.executemany("INSERT INTO localized_strings VALUES (?,?,?)", strings)
            conn.commit()
            conn.close()
            self.assertIsNone(panel_icons.cached_icons(db))
            with mock.patch("ddo_offline.dat_reader.TurbineDatArchive", FakeArchive):
                icons = panel_icons.build_icon_index(db, Path(tmp))
            self.assertEqual(icons["class:Fighter"], "41000032")
            self.assertEqual(icons["heroic:Fighter"], "41000020")
            self.assertNotIn("racial:Elf", icons)
            self.assertEqual(panel_icons.cached_icons(db), icons)
            self.assertEqual(panel_icons.icons_or_start_build(db, Path(tmp))["icons"], icons)
