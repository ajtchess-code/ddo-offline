"""Regression tests for the 2026-12-02 fixes:

- ConfirmSequence batching (no more endless ack ping-pong) + on_tick() flush
- Per-tick movement integration and quiet idle acks (stop-slide fix)
- Heightmap outlier filtering / vertical continuity
- Jeets' starter weapon: new entities keep their captured channel seq, chosen weapon swaps the DID
- Combat-mode flags cleared after spawn
"""

from __future__ import annotations

import struct
import time
import unittest

from ddo_offline.ddo_world_flow import (
    CAPTURED_BOLTS_DID,
    CAPTURED_CROSSBOW_DID,
    JEETS_GRANT_AMMO_IID,
    JEETS_GRANT_WEAPON_IID,
    JEETS_WEAPON_GRANT_STEP,
    PendingZoneTransfer,
    _apply_weapon_choice_to_entry,
    _renumber_entry_subchannels,
    build_jeets_dialogue_step_packets,
    resolve_jeets_weapon_choice,
)
from ddo_offline.turbine_protocol import (
    ACTION_ACK,
    ACTION_CONFIRM_SEQ,
    CONFIRM_INTERVAL,
    TurbineHandshakeHandler,
    TurbineHeader,
    TurbineSession,
)
from ddo_offline.udp_server import inspect_turbine_datagram
from ddo_offline.world_combat import (
    PROP_IN_COMBAT_MODE,
    LiveZoneCombatState,
    _clean_height_points,
    sample_zone_ground_z,
)
from ddo_offline.wire_properties import encode_prop_id
from tests.test_turbine_protocol import LIVE_WORLD_SYN_HEX

ADDR = ("127.0.0.1", 10547)


def _move_sub(tick: int, moves: bytes, yaws: bytes) -> bytes:
    """Build a C->S `03 40 02 ... 27` movement sub-object with a 4-slot input ring buffer."""
    d27 = (
        b"\x00"
        + bytes.fromhex("56d74c0aaa678541")
        + bytes.fromhex("9ab17b08aa678541")
        + b"\x01"
        + struct.pack("<I", tick)
        + moves
        + b"\x00\x00\x00\x00"
        + yaws
        + yaws
        + b"\xfc\xfc\xfc\xfc"
        + b"\x00\x00\x00\x00"
    )
    return b"\x03\x40\x02\x70\x04\x27" + struct.pack("<H", len(d27)) + d27


class TestConfirmBatching(unittest.TestCase):
    def _established_world_session(self) -> tuple[TurbineHandshakeHandler, TurbineSession, int]:
        handler = TurbineHandshakeHandler(server_id=0x00F1, quiet=True, send_login_sequence=False)
        syn_raw = bytes.fromhex(LIVE_WORLD_SYN_HEX)
        synack = handler.handle_packet(
            inspect_turbine_datagram(syn_raw, channel="world", remote_addr=ADDR), syn_raw, None, ADDR
        )
        assert isinstance(synack, bytes)
        startup_key = struct.unpack_from("<Q", synack[22:], 8)[0]
        sid = struct.unpack_from(">H", synack[22:], 18)[0]
        ack_body = struct.pack("<Q", startup_key)[::-1] + (b"\xAA" * 16) + struct.pack(">I", 0x12345678)
        ack_raw = TurbineHeader(sid, len(ack_body), ACTION_ACK, 0, 0, 0x0001E58E).pack_unencrypted(ack_body)
        handler.handle_packet(inspect_turbine_datagram(ack_raw, channel="world", remote_addr=ADDR), ack_raw, None, ADDR)
        return handler, handler.sessions_by_id[("world", sid)], sid

    def _client_confirm_pkt(self, sid: int, seq: int) -> bytes:
        # A minimal sequenced client packet that only carries a ConfirmSequence of the server's seq.
        body = struct.pack(">I", 1)
        return TurbineHeader(sid, len(body), ACTION_CONFIRM_SEQ, seq, 0, 0x0001E58E).pack_raw20(body)

    def test_burst_of_client_packets_gets_one_confirm_then_tick_flush(self) -> None:
        handler, session, sid = self._established_world_session()
        session.last_confirm_ts = 0.0
        confirms = 0
        for seq in range(2, 12):
            raw = self._client_confirm_pkt(sid, seq)
            out = handler.handle_packet(inspect_turbine_datagram(raw, channel="world", remote_addr=ADDR), raw, None, ADDR)
            for pkt in out or []:
                if pkt[4:8] == ACTION_CONFIRM_SEQ:
                    confirms += 1
        # 10 back-to-back packets -> exactly one immediate confirm (the rest are batched)
        self.assertEqual(confirms, 1)
        self.assertTrue(session.confirm_pending)
        self.assertEqual(session.highest_client_seq, 11)

        # Nothing flushed before the interval elapses...
        session.last_confirm_ts = time.time()
        self.assertEqual([o for o in handler.on_tick() if o[2][4:8] == ACTION_CONFIRM_SEQ], [])
        # ...then exactly one confirm of the HIGHEST seq goes out.
        session.last_confirm_ts = time.time() - CONFIRM_INTERVAL - 0.01
        flushed = [o for o in handler.on_tick() if o[2][4:8] == ACTION_CONFIRM_SEQ]
        self.assertEqual(len(flushed), 1)
        chan, addr, pkt = flushed[0]
        self.assertEqual((chan, addr), ("world", ADDR))
        self.assertEqual(struct.unpack_from(">I", pkt, 20)[0], 11)
        self.assertFalse(session.confirm_pending)


class TestMovement(unittest.TestCase):
    def _state(self) -> tuple[LiveZoneCombatState, TurbineSession]:
        s = TurbineSession(channel="zone", endpoint=ADDR, session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        return st, s

    def test_each_tick_uses_its_own_heading(self) -> None:
        st, s = self._state()
        st.handle_movement_packet(s, _move_sub(100, b"\x80\x80\x80\x80", b"\x00\x00\x00\x00"))
        x0, y0 = st.pos_x, st.pos_y
        # Two ticks: one running north (yaw 0x00), one running east (yaw 0x40) with smooth acceleration
        st.handle_movement_packet(s, _move_sub(102, b"\x80\x80\xf8\xf8", b"\x00\x00\x00\x40"))
        self.assertGreater(st.pos_y - y0, 0.25)  # north tick (heading 0x00 is valid!)
        self.assertLess(st.pos_y - y0, 0.70)
        self.assertGreater(st.pos_x - x0, 0.15)  # east tick used its own heading
        self.assertLess(st.pos_x - x0, 0.70)

    def test_stop_sends_one_ack_then_stays_quiet(self) -> None:
        st, s = self._state()
        acks = []
        tick = 200
        for _ in range(12):  # run forward
            tick += 1
            acks.append(st.handle_movement_packet(s, _move_sub(tick, b"\xf8\xf8\xf8\xf8", b"\x10\x10\x10\x10")))
        tick += 1
        stop_ack = st.handle_movement_packet(s, _move_sub(tick, b"\xf8\xf8\x8f\x80", b"\x10\x10\x10\x10"))
        self.assertIsNotNone(stop_ack)  # one settle ack exactly when the player stops
        idle = []
        for _ in range(20):  # 2 s idle
            tick += 1
            idle.append(st.handle_movement_packet(s, _move_sub(tick, b"\x80\x80\x80\x80", b"\x10\x10\x10\x10")))
        # Quiet for the first 7 idle ticks (no per-tick jitter), then throttled keepalive ACKs every 8 ticks
        # so DDO's ~29-tick client prediction window never overflows during NPC dialogue.
        self.assertEqual([a for a in idle[:7] if a is not None], [])
        self.assertEqual(len([a for a in idle if a is not None]), 2)

    def test_empty_slots_are_ignored(self) -> None:
        st, s = self._state()
        self.assertIsNone(st.handle_movement_packet(s, _move_sub(50, b"\x00\x00\x00\x00", b"\x00\x00\x00\x00")))


class TestHeightmap(unittest.TestCase):
    def test_flying_outlier_and_garbage_removed(self) -> None:
        pts = [[10.0 + i, 10.0, 200.0] for i in range(5)] + [[12.0, 10.5, 335.0], [0.0, 3964.0, 0.0]]
        cleaned = _clean_height_points(pts)
        self.assertEqual(len(cleaned), 5)
        self.assertTrue(all(z == 200.0 for _x, _y, z in cleaned))

    def test_vertical_step_is_limited(self) -> None:
        z = sample_zone_ground_z("no_such_zone", 0.0, 0.0, fallback_z=100.0)
        self.assertEqual(z, 100.0)


class TestJeetsWeapon(unittest.TestCase):
    def test_new_entities_keep_captured_seq(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        entry = {
            "kind": "data",
            "seq": 1,
            "pieces": [["040001000000" + JEETS_GRANT_WEAPON_IID.hex() + "80", "00"]],
        }
        out = _renumber_entry_subchannels(entry, st, {})
        h = bytes.fromhex(out["pieces"][0][0])
        self.assertEqual(struct.unpack_from("<H", h, 4)[0], 0)  # still update #0
        self.assertEqual(st.entity_seqs[JEETS_GRANT_WEAPON_IID], 1)  # next update is #1

    def test_melee_choice_swaps_did_and_drops_bolts(self) -> None:
        cross_le = struct.pack("<I", CAPTURED_CROSSBOW_DID).hex()
        bolts_le = struct.pack("<I", CAPTURED_BOLTS_DID).hex()
        entry = {
            "kind": "data",
            "seq": 1,
            "pieces": [
                ["040001000000" + JEETS_GRANT_WEAPON_IID.hex() + "80", "0004" + cross_le],
                ["040001000000" + JEETS_GRANT_AMMO_IID.hex() + "80", "0004" + bolts_le],
                ["0240010044015e05", "0048b781c7"],
            ],
        }
        out = _apply_weapon_choice_to_entry(entry, 0x70011111, None)
        self.assertEqual(len(out["pieces"]), 2)
        self.assertIn(struct.pack("<I", 0x70011111).hex(), out["pieces"][0][1])
        self.assertNotIn(cross_le, out["pieces"][0][1])
        ranged = _apply_weapon_choice_to_entry(entry, 0x70012222, 0x70013333)
        self.assertEqual(len(ranged["pieces"]), 3)
        self.assertIn(struct.pack("<I", 0x70013333).hex(), ranged["pieces"][1][1])

    def test_grant_step_builds_with_swapped_weapon(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        s = TurbineSession(channel="zone", endpoint=ADDR, session_id=2)
        s.seq_server = 2
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x1000,
            subscription="DDO_OFFLINE_SUB",
            created_at=time.time(),
        )
        pkts, _ = build_jeets_dialogue_step_packets(
            s, tr, step=JEETS_WEAPON_GRANT_STEP, combat_state=st, weapon_did=0x70011111, ammo_did=None
        )
        blob = b"".join(pkts)
        self.assertTrue(pkts)
        self.assertIn(struct.pack("<I", 0x70011111), blob)
        self.assertNotIn(struct.pack("<I", CAPTURED_CROSSBOW_DID), blob)
        self.assertNotIn(JEETS_GRANT_AMMO_IID, blob)
        # Melee pick: Jeets says his melee line, not the crossbow one.
        self.assertIn(struct.pack("<I", 0x0AE40153), blob)
        self.assertNotIn(struct.pack("<II", 0x0AE40152, 0x25007FFC), blob)

    def test_ranged_grant_keeps_shoot_line(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        s = TurbineSession(channel="zone", endpoint=ADDR, session_id=2)
        s.seq_server = 2
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x1000,
            subscription="DDO_OFFLINE_SUB",
            created_at=time.time(),
        )
        pkts, _ = build_jeets_dialogue_step_packets(
            s, tr, step=JEETS_WEAPON_GRANT_STEP, combat_state=st, weapon_did=0x70018C06, ammo_did=0x700033FA
        )
        blob = b"".join(pkts)
        self.assertIn(struct.pack("<II", 0x0AE40152, 0x25007FFC), blob)

    def test_choice_resolution_defaults(self) -> None:
        name, did, ammo = resolve_jeets_weapon_choice(4)
        self.assertEqual(name, "Light Crossbow and Bolts")
        self.assertEqual((did, ammo), (CAPTURED_CROSSBOW_DID, CAPTURED_BOLTS_DID))

    def test_menu_click_positions(self) -> None:
        # Click payload carries the option position; the menu's exit-type option (-1) is the Rapier.
        self.assertEqual(resolve_jeets_weapon_choice(0)[0], "Great Axe")
        self.assertEqual(resolve_jeets_weapon_choice(5)[0], "Longbow and Arrows")
        name, did, ammo = resolve_jeets_weapon_choice(-1)
        self.assertEqual((name, did, ammo), ("Rapier", 0x7000B8F4, None))


class TestSpawnFlags(unittest.TestCase):
    def test_stats_sync_clears_combat_mode(self) -> None:
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        s = TurbineSession(channel="zone", endpoint=ADDR, session_id=2)
        s.seq_server = 2
        pkt = st.build_player_stats_sync_packet(s)
        self.assertIn(b"\x00" + encode_prop_id(PROP_IN_COMBAT_MODE) + b"\x00", pkt)


if __name__ == "__main__":
    unittest.main()


class TestStarterWeaponFinder(unittest.TestCase):
    def test_finder_self_checks_and_maps_names(self) -> None:
        from unittest import mock

        from ddo_offline import starter_weapons as sw

        names = {
            0x7901580E: "Moldy Light Crossbow[E]",
            0x79015809: "Rapier",  # same weapon type without the starter prefix: must lose
            0x7901580F: "Alchemical Longsword",  # wrong prefix: must never be used
            0x79015810: "Moldy Rapier[E]",
            0x79015811: "Moldy Long Sword[E]",
            0x79015812: "Moldy Great Axe[E]",
            0x79015813: "Moldy Heavy Mace[E]",
            0x79015814: "Moldy Quarterstaff[E]",
            0x79015815: "Moldy Longbow[E]",
            0x790033FC: "Arrows",
            0x790033F0: "Lyardiir Arrowfel[mn]",  # not plain arrows
            0x790033FB: "Bolts",
        }

        class FakeArchive:
            def __init__(self, _p):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def find_entry(self, did):
                return did if did in names else None

            def read_entry_data(self, entry, decompress=True):
                return entry

        def fake_parse(raw, _defs, _strings):
            return {"properties": {"Name": names[raw]}}

        with mock.patch.object(sw, "TurbineDatArchive", FakeArchive), mock.patch.object(
            sw, "parse_weenie_properties", fake_parse
        ):
            res = sw.find_starter_weapons(sw.Path("x.dat"), {}, {}, window=0x20)
        self.assertTrue(res["ok"])
        w = res["weapons"]
        self.assertEqual(w["Rapier"]["did"], "0x70015810")
        self.assertIsNone(w["Rapier"]["ammo_did"])
        self.assertEqual(w["Longbow and Arrows"]["ammo_did"], "0x700033FC")
        self.assertEqual(w["Long Sword"]["did"], "0x70015811")
        self.assertIn("Long Sword", res["near_misses"])

        # No starter-prefixed match -> weapon stays unmapped instead of grabbing a random item
        del names[0x79015811]
        with mock.patch.object(sw, "TurbineDatArchive", FakeArchive), mock.patch.object(
            sw, "parse_weenie_properties", fake_parse
        ):
            res2 = sw.find_starter_weapons(sw.Path("x.dat"), {}, {}, window=0x20)
        self.assertIsNone(res2["weapons"]["Long Sword"]["did"])

        names[0x7901580E] = "Something Else"
        with mock.patch.object(sw, "TurbineDatArchive", FakeArchive), mock.patch.object(
            sw, "parse_weenie_properties", fake_parse
        ):
            bad = sw.find_starter_weapons(sw.Path("x.dat"), {}, {}, window=0x20)
        self.assertFalse(bad["ok"])


class TestLocalStringFallback(unittest.TestCase):
    def test_token_resolved_from_raw_table_bytes(self) -> None:
        from ddo_offline.starter_weapons import _LocalStrings, _names_from_props

        text = "Light Crossbow"
        raw = (
            b"\x00" * 20
            + struct.pack("<III", 0x0DA44875, 0, 1)
            + bytes([len(text)])
            + text.encode("utf-16-le")
            + b"\x00" * 8
        )
        ls = _LocalStrings(None)
        ls._tables[0x250104EB] = ({}, raw)
        props = {"Name": {"table_did": "0x250104EB", "token_id": "0x0DA44875"}}
        self.assertEqual(_names_from_props(props, ls), ["Light Crossbow"])


class TestStarterWeaponFullScan(unittest.TestCase):
    def test_full_scan_uses_shared_name_table(self) -> None:
        from types import SimpleNamespace
        from unittest import mock

        from ddo_offline import starter_weapons as sw

        T = struct.pack("<I", 0x250104EB)
        items = {
            0x7901580E: ("Moldy Light Crossbow[E]", "0x250104EB"),
            0x79020001: ("Rusty Rapier[E]", "0x250104EB"),
            0x79020002: ("Rapier", "0x250019E0"),  # other table -> ignored
            0x79020003: ("Rusty Great Axe[E]", "0x250104EB"),
            0x79020004: ("Rusty Great Axe of Doom", "0x250104EB"),  # 2 axes -> ambiguous, not auto-picked
        }

        class FakeArchive:
            def __init__(self, _p):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def find_entry(self, did):
                return SimpleNamespace(did=did) if did in items else None

            def iter_entries(self):
                for d in items:
                    yield SimpleNamespace(did=d)

            def read_entry_data(self, entry, decompress=True):
                return struct.pack("<I", entry.did) + (T if items[entry.did][1] == "0x250104EB" else b"")

        def fake_parse(raw, _defs, _strings):
            did = struct.unpack_from("<I", raw, 0)[0]
            name, table = items[did]
            return {"properties": {"Name": {"table_did": table, "token_id": "0x1", "text": name}}}

        with mock.patch.object(sw, "TurbineDatArchive", FakeArchive), mock.patch.object(
            sw, "parse_weenie_properties", fake_parse
        ):
            res = sw.full_scan_starter_weapons(sw.Path("x.dat"), {}, {})
        self.assertTrue(res["ok"])
        self.assertEqual(res["weapons"]["Rapier"]["did"], "0x70020001")
        self.assertIsNone(res["weapons"]["Great Axe"]["did"])
        self.assertEqual(len(res["candidates"]["Great Axe"]), 2)
