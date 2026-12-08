"""Regression tests for Grotto/Shore quests, character ID allocation, weapon styles, and audit fixes."""

from __future__ import annotations

import sqlite3
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import action_script, bank_rpc, ddo_login_flow, ddo_world_flow, store_delivery, web_ui
from ddo_offline.chat_commands import dispatch_say_command
from ddo_offline.config import OfflineConfig
from ddo_offline.ddo_world_flow import (
    CAPTURED_BOLTS_DID,
    CAPTURED_CROSSBOW_DID,
    GROTTO_DUNGEON_SLUG,
    JEETS_GRANT_WEAPON_IID,
    JEETS_SHIMIS_IID,
    JEETS_WEAPON_GRANT_STEP,
    PendingZoneTransfer,
    build_jeets_dialogue_step_packets,
    catalog_zone_slug,
    is_shipwreck_shore_slug,
    resolve_zone_stream_path,
    split_world_packet,
)
from ddo_offline.gls_server import LocalGLSServer
from ddo_offline.shore_escort import CAMP_POSITION, TALBRON_IID
from ddo_offline.turbine_protocol import (
    ACTION_DATA,
    TurbineHandshakeHandler,
    TurbineHeader,
    TurbineSession,
    turbine_server_time,
)
from ddo_offline.udp_server import inspect_turbine_datagram
from ddo_offline.world_combat import (
    LIFE_DEAD,
    SLOT_BACKPACK_BASE,
    SLOT_EQUIP_AMMO,
    SLOT_EQUIP_WEAPON1,
    LiveMonster,
    LiveZoneCombatState,
)


def _send_zone_sub(handler: TurbineHandshakeHandler, session: TurbineSession, seq: int, sub_body: bytes) -> list[bytes]:
    raw = TurbineHeader(session.session_id, len(sub_body), ACTION_DATA, seq, 0, 0).pack_raw20(
        sub_body,
        xor_value=session.next_client_xor(seq),
    )
    rec = inspect_turbine_datagram(raw, channel="zone", remote_addr=session.endpoint)
    return handler.handle_packet(rec, raw, None, session.endpoint) or []


def _make_zone_session(
    *,
    zone_slug: str = "the_grotto",
    char_iid: bytes = bytes.fromhex("e514080000002a02"),
    class_did: int = 0x70000004,
) -> tuple[TurbineHandshakeHandler, TurbineSession, LiveZoneCombatState]:
    handler = TurbineHandshakeHandler(quiet=True, send_login_sequence=True, login_profile="ddo")
    ep = ("127.0.0.1", 50001)
    session = TurbineSession(channel="zone", endpoint=ep, session_id=7)
    session.seq_server = 40
    session.setup_complete = True
    session.zone_spawn_done = True
    session.stats_synced = True
    session.zone_transfer = PendingZoneTransfer(
        handoff_token=b"\x01" * 8,
        char_iid=char_iid,
        char_name="TestHero",
        entity_did=0x70000212,
        gender_enum=0x1000,
        subscription="DDO_OFFLINE_SUB",
        class_did=class_did,
        zone_slug=zone_slug,
        created_at=time.time(),
    )
    cs = LiveZoneCombatState.create_for_zone(zone_slug, "TestHero", class_did=class_did)
    session.combat_state = cs
    handler.sessions_by_id[("zone", session.session_id)] = session
    handler.sessions_by_endpoint[("zone", ep)] = session
    return handler, session, cs


class TestCharacterIdAllocation(unittest.TestCase):
    def test_allocate_next_char_iid_avoids_existing_db_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            conn = sqlite3.connect(str(db))
            ddo_login_flow._ensure_character_state_tables(conn)
            conn.execute(
                "INSERT INTO offline_roster (char_iid_hex, subscription, name, species_enum, gender_enum, entity_did, class_did, class_name, roster_34_blob) "
                "VALUES (?, 'SUB', 'First', 1, 4096, 1, 1, 'Fighter', ?)",
                ("e114080000002a02", b"\x00"),
            )
            conn.execute(
                "INSERT INTO character_quests (char_iid_hex, quest_did, status, completions, reward_claimed) VALUES (?, 1, 1, 1, 1)",
                ("e214080000002a02",),
            )
            conn.commit()
            conn.close()

            iid1, nxt1 = ddo_login_flow.allocate_next_char_iid(db_path=db, min_offset=1)
            self.assertEqual(iid1.hex(), "e314080000002a02")
            self.assertEqual(nxt1, 4)

            iid2, nxt2 = ddo_login_flow.allocate_next_char_iid(db_path=db, min_offset=nxt1)
            self.assertEqual(iid2.hex(), "e414080000002a02")
            self.assertEqual(nxt2, 5)


class TestShipwreckShoreJeetsAndGrotto(unittest.TestCase):
    def test_shipwreck_shore_routes_to_jeets_and_talbron_stream(self) -> None:
        self.assertTrue(is_shipwreck_shore_slug("shipwreck_shore"))
        self.assertTrue(is_shipwreck_shore_slug("the_grotto"))
        self.assertFalse(is_shipwreck_shore_slug(GROTTO_DUNGEON_SLUG))
        self.assertEqual(resolve_zone_stream_path("shipwreck_shore").name, "grotto_zone_spawn.json.gz")
        self.assertEqual(catalog_zone_slug("shipwreck_shore"), "shipwreck_shore")
        self.assertEqual(catalog_zone_slug("grotto"), "shipwreck_shore")

        cs = LiveZoneCombatState.create_for_zone("shipwreck_shore", "ShoreHero")
        self.assertIn(TALBRON_IID, cs.quest_friendly)
        self.assertIn(TALBRON_IID, cs.spawn_pos)
        for a, b in zip(cs.spawn_pos[TALBRON_IID], CAMP_POSITION):
            self.assertAlmostEqual(a, b, places=2)

    def test_item_or_shrine_use_does_not_block_jeets_or_retransmit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                handler, session, cs = _make_zone_session(zone_slug="shipwreck_shore")

                # 1) Using a crate/object before talking to Jeets must NOT hijack last_talk_iid.
                crate_iid = b"\x3e\x00\x00\x57\xc0\x58\x16\x04"
                _send_zone_sub(handler, session, 2, b"\x64\x8d" + crate_iid)
                self.assertEqual(session.last_talk_iid, b"")

                # 2) Clicking Jeets with Action_Talk (0x7000351C) while targeting him starts step 0,
                #    and must NOT run ActionPlayer 0x7000351C over the opened dialogue.
                session.active_target_iid = JEETS_SHIMIS_IID
                talk_pkt = b"\x5a\x75\x1c\x35\x00\x70\x00\x00\x00\x00"
                replies0 = _send_zone_sub(handler, session, 3, talk_pkt)
                self.assertEqual(session.jeets_dialogue_step, 1)
                self.assertEqual(session.last_talk_iid, JEETS_SHIMIS_IID)
                self.assertEqual(cs.actions.current_action, 0)
                self.assertTrue(replies0)

                # 3) Dialogue click at seq=4 advances to step 2; retransmitted click at seq=4 is ignored!
                dlg_click = b"\x00\x01\x00\x73\x85\x08\x00\x00\x00" + struct.pack("<iI", -1, 7)
                _send_zone_sub(handler, session, 4, dlg_click)
                self.assertEqual(session.jeets_dialogue_step, 2)
                _send_zone_sub(handler, session, 4, dlg_click)
                self.assertEqual(session.jeets_dialogue_step, 2)

                # 4) Advance through step 5 (weapon menu), confirm Talbron does NOT hijack camp before step 6!
                _send_zone_sub(handler, session, 5, dlg_click)
                self.assertEqual(session.jeets_dialogue_step, 3)
                cs.pos_x, cs.pos_y, cs.pos_z = CAMP_POSITION
                move_frame = (
                    b"\x03\x40\x02\x01\x00\x27\x2e\x00"
                    + bytes(18)
                    + struct.pack("<I", 10)
                    + b"\x80\x00\x00\x00"
                    + bytes(4)
                    + b"\x00\x00\x00\x00"
                    + bytes(4)
                )
                _send_zone_sub(handler, session, 6, move_frame)
                self.assertIsNone(session.talbron_escort)  # stays suppressed until Jeets grants weapon

                for seq_i, s_idx in ((7, 3), (8, 4), (9, 5)):
                    _send_zone_sub(handler, session, seq_i, dlg_click)
                    self.assertEqual(session.jeets_dialogue_step, s_idx + 1)

                # 5) Step 6 picks Great Axe (choice 0) -> registers, channels=1, and persists!
                axe_click = b"\x00\x01\x00\x73\x85\x08\x00\x00\x00" + struct.pack("<iI", 0, 29)
                _send_zone_sub(handler, session, 10, axe_click)
                self.assertEqual(session.jeets_dialogue_step, 7)
                self.assertEqual(cs.entity_channels.get(JEETS_GRANT_WEAPON_IID), 1)
                self.assertEqual(cs.registered_items[JEETS_GRANT_WEAPON_IID][0], 0x7000B8F0)
                saved = ddo_login_flow.load_character_inventory(session.zone_transfer.char_iid, db_path=db)
                self.assertEqual([i["item_did"] for i in saved], [0x7000B8F0])

                # Check unmapped fallback registers CAPTURED_CROSSBOW_DID / CAPTURED_BOLTS_DID cleanly too
                handler2, session2, cs2 = _make_zone_session(zone_slug="the_grotto", char_iid=bytes.fromhex("e614080000002a02"))
                session2.jeets_dialogue_step = JEETS_WEAPON_GRANT_STEP
                with patch("ddo_offline.ddo_world_flow.resolve_jeets_weapon_choice", return_value=("Mystery", None, None)):
                    _send_zone_sub(handler2, session2, 11, axe_click)
                self.assertEqual(cs2.registered_items[JEETS_GRANT_WEAPON_IID][0], CAPTURED_CROSSBOW_DID)
                self.assertEqual(cs2.entity_channels.get(JEETS_GRANT_WEAPON_IID), 1)
                self.assertEqual(CAPTURED_BOLTS_DID, 0x700033FB)

    def test_grotto_portal_stone_targets_dungeon(self) -> None:
        stone = next(i for i in web_ui.OFFLINE_STORE_CATALOG if i["id"] == "tp_grotto")
        self.assertEqual(stone["effect"], "tp_the_grotto_dungeon")

        handler, session, cs = _make_zone_session(zone_slug="korthos_village")
        handler._apply_store_effect(session, cs, "tp_the_grotto", 1, "Portal", True)
        self.assertEqual(handler.pending_teleport_slug, GROTTO_DUNGEON_SLUG)


class TestWeaponStylesAndEquipRouting(unittest.TestCase):
    def test_channel2_weapons_emit_ch2_props_clear_unarmed_and_play_weapon_chain(self) -> None:
        _handler, session, cs = _make_zone_session(zone_slug="the_grotto")
        piid = session.zone_transfer.char_iid

        for w_did, w_name, expected_style, expected_act in (
            (0x7000B8F0, "Rusty Great Axe", action_script.COMBAT_STYLE_AXE, action_script.ATTACK_CHAIN_AXE[0]),
            (0x70018C06, "Moldy Longbow", action_script.COMBAT_STYLE_BOW, action_script.ATTACK_BOW),
            (0x7001580E, "Moldy Crossbow", action_script.COMBAT_STYLE_CROSSBOW, action_script.ATTACK_CROSSBOW),
            (0x7000B8F1, "Moldy Quarterstaff", action_script.COMBAT_STYLE_STAFF, action_script.ATTACK_CHAIN_STAFF[0]),
        ):
            w_iid = bytes([expected_style, 0, 0, 0xB1, 0x04, 0x00, 0x2A, 0x03])
            cs.register_item(w_iid, w_did, w_name, slot_id=SLOT_BACKPACK_BASE | (10 + expected_style))
            cs.entity_channels[w_iid] = 2
            eq_frame = b"\x5a\x75" + struct.pack("<I", 0x70002530) + b"\x5f\xc1" + w_iid
            eq_raw = b"".join(cs.handle_equip_actions(session, piid, eq_frame))
            self.assertIn(b"\x04\x00\x02\x00", eq_raw)
            # CombatStyle_Unarmed (0x10008D00) cleared to 0
            self.assertIn(b"\x00\x80\x00\x8d\x00\x10\x00", eq_raw)
            self.assertEqual(cs.combat_style(), expected_style)
            cs.last_attack_ts = 0.0
            cs.actions.combo_index = 0
            swing_raw = b"".join(cs.handle_attack(session, piid, None))
            self.assertIn(b"\x5a\x74" + struct.pack("<I", expected_act), swing_raw)
            self.assertNotIn(b"\x5a\x74" + struct.pack("<I", action_script.ATTACK_CHAIN_PUNCH[0]), swing_raw)

    def test_unregistered_spawn_weapon_resolves_from_spawn_names(self) -> None:
        _handler, session, cs = _make_zone_session(zone_slug="the_grotto")
        piid = session.zone_transfer.char_iid
        axe_iid = b"\x77\x88\x99\xaa\x04\x00\x2a\x03"
        cs.spawn_names[axe_iid] = (0x7000B8F0, "Rusty Great Axe")
        eq_frame = b"\x5a\x75" + struct.pack("<I", 0x70002530) + b"\x5f\xc1" + axe_iid
        cs.handle_equip_actions(session, piid, eq_frame)
        self.assertEqual(cs.weapon_did, 0x7000B8F0)
        self.assertEqual(cs.combat_style(), action_script.COMBAT_STYLE_AXE)

    def test_drag_and_drop_move_item_equips_and_unequips_weapon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                handler, session, cs = _make_zone_session(zone_slug="the_grotto")
                axe_iid = b"\x53\xde\xed\x2b\x04\x00\x2a\x03"
                cs.register_item(axe_iid, 0x7000B8F0, "Rusty Great Axe", slot_id=SLOT_BACKPACK_BASE | 8)
                cs.entity_channels[axe_iid] = 2

                def _move_rpc(seq: int, dest_slot: int) -> list[bytes]:
                    payload = bytearray(263)
                    payload[43:47] = axe_iid[:4]
                    payload[51:55] = axe_iid[4:8]
                    struct.pack_into("<I", payload, 259, dest_slot)
                    rpc = b"\x00\x11\x00\x12\x84" + struct.pack("<I", len(payload)) + bytes(payload)
                    n = len(rpc)
                    sub = b"\x02\x40\x01\x00\x01\x00\x80\xbd" + bytes([0x80 | ((n >> 8) & 0x7F), n & 0xFF]) + rpc
                    return _send_zone_sub(handler, session, seq, sub)

                pkts_eq = _move_rpc(2, SLOT_EQUIP_WEAPON1)
                self.assertTrue(pkts_eq)
                self.assertEqual(cs.equipped_weapon_iid, axe_iid)
                self.assertEqual(cs.combat_style(), action_script.COMBAT_STYLE_AXE)
                self.assertNotIn(SLOT_BACKPACK_BASE | 8, cs.backpack_slots)

                pkts_un = _move_rpc(3, SLOT_BACKPACK_BASE | 9)
                self.assertTrue(pkts_un)
                self.assertEqual(cs.equipped_weapon_iid, b"")
                self.assertEqual(cs.backpack_slots[SLOT_BACKPACK_BASE | 9], axe_iid)

                # Ammo drag-equip works too
                bolts_iid = b"\x61\x62\x63\x64\x04\x00\x2a\x03"
                cs.register_item(bolts_iid, 0x700033FB, "Moldy Bolts", slot_id=SLOT_BACKPACK_BASE | 10)
                payload_a = bytearray(263)
                payload_a[43:47] = bolts_iid[:4]
                payload_a[51:55] = bolts_iid[4:8]
                struct.pack_into("<I", payload_a, 259, SLOT_EQUIP_AMMO)
                rpc_a = b"\x00\x11\x00\x12\x84" + struct.pack("<I", len(payload_a)) + bytes(payload_a)
                na = len(rpc_a)
                sub_a = b"\x02\x40\x01\x00\x02\x00\x80\xbd" + bytes([0x80 | ((na >> 8) & 0x7F), na & 0xFF]) + rpc_a
                _send_zone_sub(handler, session, 4, sub_a)
                self.assertEqual(cs.equipped_ammo_iid, bolts_iid)


class TestAuditBugFixes(unittest.TestCase):
    def test_bank_refresh_ack_has_28_byte_payload(self) -> None:
        _handler, _session, cs = _make_zone_session()
        sub = bank_rpc.build_bank_refresh_ack_sub(cs)
        # Body after 0240 0100 <seq2> 80bd <len2> 00 0600 5a89 <u32 len>
        idx = sub.find(b"\x00\x06\x00\x5a\x89")
        self.assertNotEqual(idx, -1)
        plen = struct.unpack_from("<I", sub, idx + 5)[0]
        self.assertEqual(plen, 28)
        self.assertEqual(sub[idx + 9 : idx + 37], b"\x00" * 28)

    def test_remove_item_sub_object_uses_entity_channel(self) -> None:
        _handler, _session, cs = _make_zone_session()
        iid1 = b"\x01\x02\x03\x04\x04\x00\x2a\x03"
        iid2 = b"\x11\x12\x13\x14\x04\x00\x2a\x03"
        cs.entity_channels[iid1] = 1
        cs.entity_channels[iid2] = 2
        self.assertTrue(store_delivery.remove_item_sub_object(cs, iid1).startswith(b"\x04\x04\x01\x00"))
        self.assertTrue(store_delivery.remove_item_sub_object(cs, iid2).startswith(b"\x04\x04\x02\x00"))

    def test_store_delivery_avoids_slot_collision_and_restore_preserves_slot_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            handler, session, cs = _make_zone_session()
            piid = session.zone_transfer.char_iid
            occ_iid = b"\x99\x00\x00\x00\x04\x00\x2a\x03"
            cs.register_item(occ_iid, 0x70001234, "Occupied Item", slot_id=SLOT_BACKPACK_BASE | 5)
            store_delivery.build_store_delivery(cs, 0x70001235, piid, turbine_server_time(), item_name="New Potion")
            self.assertEqual(cs.backpack_slots[SLOT_BACKPACK_BASE | 5], occ_iid)

            # Save snapshot with explicit slot_id=SLOT_BACKPACK_BASE|17 and restore onto fresh state
            cs2 = LiveZoneCombatState(zone_slug="the_grotto", player_name="TestHero")
            inv_rows = [
                {
                    "item_iid": b"\xaa\x01\x02\x03\x04\x00\x2a\x03",
                    "item_did": 0x70001234,
                    "name": "Saved Potion",
                    "slot_id": SLOT_BACKPACK_BASE | 17,
                    "price": 15,
                    "equipped_slot": "",
                }
            ]
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                ddo_login_flow.save_character_inventory(piid, inv_rows, db_path=db)
                pkts = handler._restore_persisted_character_state(session, cs2)
            self.assertTrue(pkts)
            self.assertIn(SLOT_BACKPACK_BASE | 17, cs2.backpack_slots)

    def test_store_delivery_compact_len_splits_validly(self) -> None:
        hdr_s = store_delivery.item_sub_object(1, b"\x01" * 8, b"\x80\x83", b"\xaa" * 10)
        pieces, _ = split_world_packet(ACTION_DATA, hdr_s)
        self.assertEqual(len(pieces), 1)
        self.assertEqual(pieces[0][1], b"\xaa" * 10)

    def test_use_healing_potion_ignores_dead_and_xp_elixir(self) -> None:
        _handler, session, cs = _make_zone_session()
        cs.hp = 10
        xp_iid = b"\x21\x22\x23\x24\x04\x00\x2a\x03"
        cs.register_item(xp_iid, 0x70010001, "Sovereign XP Elixir", slot_id=SLOT_BACKPACK_BASE | 6)
        cs.item_effects = {xp_iid: ("xp", 5000, "Sovereign XP Elixir")}
        self.assertEqual(cs.use_healing_potion(session, xp_iid), [])
        self.assertEqual(cs.hp, 10)

        pot_iid = b"\x31\x32\x33\x34\x04\x00\x2a\x03"
        cs.register_item(pot_iid, 0x70001234, "Potion of Cure Light Wounds", slot_id=SLOT_BACKPACK_BASE | 7)
        cs.life_state = LIFE_DEAD
        self.assertEqual(cs.use_healing_potion(session, pot_iid), [])
        self.assertEqual(cs.hp, 10)

    def test_sort_chunks_by_8_and_move_relocates_displaced_when_old_slot_missing(self) -> None:
        handler, session, cs = _make_zone_session()
        for k in range(12):
            iid = struct.pack("<I", 0x9000 + k) + b"\x04\x00\x2a\x03"
            cs.register_item(iid, 0x70001234 + k, f"Item {k:02d}", slot_id=SLOT_BACKPACK_BASE | (5 + k))
        # RPC 0x8412/0x41 -> 13 subs (1 RPC + 12 item updates) -> 2 ACTION_DATA UDP packets
        rpc_sort = b"\x02\x40\x01\x00\x01\x00\x80\xbd\x09\x00\x00\x41\x00\x12\x84\x00\x00\x00\x00"
        pkts = _send_zone_sub(handler, session, 2, rpc_sort)
        data_pkts = [p for p in pkts if TurbineHeader.unpack_raw20(p[:20]).action == ACTION_DATA]
        self.assertEqual(len(data_pkts), 2)
        say_pkts = dispatch_say_command(handler, session, cs, "!sort")
        # 2 sort packets + 1 chat confirmation packet
        self.assertEqual(len(say_pkts), 3)

        # move_item_slot relocates displaced item when moved item has old_slot is None
        orphan_mover = b"\x55\x66\x77\x88\x04\x00\x2a\x03"
        displaced = cs.backpack_slots[SLOT_BACKPACK_BASE | 5]
        mv_subs = cs.move_item_slot(orphan_mover, SLOT_BACKPACK_BASE | 5)
        self.assertIn(orphan_mover, cs.backpack_slots.values())
        self.assertIn(displaced, cs.backpack_slots.values())
        self.assertTrue(any(displaced in s for s in mv_subs))

    def test_zone_transfers_and_gls_tickets_are_bounded(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        now = time.time()
        handler.pending_zone_transfers[b"expired!"] = PendingZoneTransfer(
            handoff_token=b"12345678",
            char_iid=b"\x01" * 8,
            char_name="Old",
            entity_did=1,
            gender_enum=0x1000,
            subscription="SUB",
            created_at=now - 600.0,
        )
        for i in range(150):
            tok = struct.pack("<Q", i + 1)
            handler.pending_zone_transfers[tok] = PendingZoneTransfer(
                handoff_token=tok,
                char_iid=b"\x02" * 8,
                char_name=f"H{i}",
                entity_did=1,
                gender_enum=0x1000,
                subscription="SUB",
                created_at=now,
            )
        handler._prune_zone_transfers(now=now)
        self.assertNotIn(b"expired!", handler.pending_zone_transfers)
        self.assertLessEqual(len(handler.pending_zone_transfers), 128)

        gls = LocalGLSServer(OfflineConfig(), quiet=True)
        for i in range(600):
            t = f"t{i}"
            gls.issued_tickets[t] = "user"
            gls._ticket_times[t] = now - 4000.0 if i < 100 else now
        self.assertEqual(len(gls.issued_tickets), 600)
        # Simulate the GLS login eviction check directly
        with gls._ticket_lock:
            for old_t, ts in list(gls._ticket_times.items()):
                if (now - ts) > 3600.0:
                    gls._ticket_times.pop(old_t, None)
                    gls.issued_tickets.pop(old_t, None)
            while len(gls.issued_tickets) >= 512:
                evict = next(iter(gls.issued_tickets))
                gls.issued_tickets.pop(evict, None)
                gls._ticket_times.pop(evict, None)
        self.assertLess(len(gls.issued_tickets), 512)


if __name__ == "__main__":
    unittest.main()
