"""Tests for live 3D combat, spellcasting, HP/SP property deltas, ghost-player filtering, and portals."""

from __future__ import annotations

import random
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from ddo_offline.ddo_login_flow import (
    delete_roster_character,
    load_roster_character_by_iid,
    save_roster_character,
)
from ddo_offline.ddo_world_flow import (
    _is_other_online_player_sub_object,
    split_world_packet,
)
from ddo_offline.turbine_protocol import (
    TurbineHeader,
    TurbineSession,
    turbine_header_checksum,
)
from ddo_offline.wire_properties import (
    CreatedCharacterSpec,
    build_character_roster_34_payload,
)
from ddo_offline.world_combat import (
    LiveZoneCombatState,
    build_server_chat_packet,
    encode_signed_int32_wire,
)
from ddo_offline.zone_importer import lookup_zone_portal


class TestWorldCombatAndPortals(unittest.TestCase):
    def _assert_valid_world_packet(self, session: TurbineSession, pkt: bytes) -> None:
        hdr = TurbineHeader.unpack_raw20(pkt[:20])
        assert hdr is not None
        body = pkt[20:]
        pieces, dchk = split_world_packet(hdr.action, body)
        self.assertGreater(len(pieces), 0)
        exp = turbine_header_checksum(
            hdr.session_id,
            hdr.data_length,
            hdr.action,
            hdr.sequence_number,
            dchk,
            hdr.ack_nr,
            xor_value=session.next_server_xor(hdr.sequence_number),
        )
        self.assertEqual(hdr.checksum, exp)

    def test_signed_int32_wire_matches_live_capture(self) -> None:
        self.assertEqual(encode_signed_int32_wire(0), b"\x00")
        self.assertEqual(encode_signed_int32_wire(38), b"\x26")
        self.assertEqual(encode_signed_int32_wire(225), b"\x80\xe1")
        # Exact match to live #08755 (`HitPoints_Shared = -10` -> `e0 f6 ff ff ff`)
        self.assertEqual(encode_signed_int32_wire(-10), bytes.fromhex("e0f6ffffff"))

    def test_stats_sync_and_live_chat_packets_checksum_valid(self) -> None:
        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)  # Sorcerer
        self.assertEqual(st.class_name, "Sorcerer")
        self.assertEqual(st.max_sp, 225)
        self.assertEqual(st.abilities["CHA"], 18)

        sync_pkt = st.build_player_stats_sync_packet(s)
        self._assert_valid_world_packet(s, sync_pkt)

        # Verify both short (<0x80) and long (>=0x80) server chat broadcasts pass split_world_packet!
        short_chat = build_server_chat_packet(s, "Hello Eberron!", seq_u16=10, msg_counter=1)
        long_chat = build_server_chat_packet(s, "A" * 150, seq_u16=11, msg_counter=2)
        self._assert_valid_world_packet(s, short_chat)
        self._assert_valid_world_packet(s, long_chat)

    def test_live_melee_combat_kill_spellcast_and_rest(self) -> None:
        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        player_iid = bytes.fromhex("e114080000002a02")
        mob_iid = bytes.fromhex("e31a1ab004002a03")

        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        rng = random.Random(42)

        # Cast spell on hostile monster -> deducts SP, lowers monster HP, emits valid packet!
        cast_pkts = st.handle_spell_cast(s, player_iid, ability_did=0x70001234, target_iid=mob_iid, rng=rng)
        self.assertEqual(len(cast_pkts), 1)
        self._assert_valid_world_packet(s, cast_pkts[0])
        self.assertEqual(st.sp, st.max_sp - 10)
        self.assertIn(mob_iid, st.monsters)
        self.assertLess(st.monsters[mob_iid].hp, st.monsters[mob_iid].max_hp)

        # Keep attacking until monster dies -> verifies Death_LifeState + XP + Gold award!
        # (A Sorcerer meleeing with STR 8 deals 1d6-1 now, so allow plenty of swings.)
        for _ in range(60):
            if not st.monsters[mob_iid].alive:
                break
            pkts = st.handle_attack(s, player_iid, mob_iid, rng=rng)
            for p in pkts:
                self._assert_valid_world_packet(s, p)
        self.assertFalse(st.monsters[mob_iid].alive)
        self.assertEqual(st.kills, 1)
        self.assertGreater(st.xp, 0)

        # Rest restores HP and SP to full
        rest_pkts = st.build_rest_packets(s)
        self.assertEqual(len(rest_pkts), 1)
        self._assert_valid_world_packet(s, rest_pkts[0])
        self.assertEqual(st.hp, st.max_hp)
        self.assertEqual(st.sp, st.max_sp)

    def test_ghost_player_filter(self) -> None:
        my_iid = bytes.fromhex("e114080000002a02")
        other_player_iid = bytes.fromhex("c313080000002a02")
        npc_iid = bytes.fromhex("3ad517b004002a03")
        template_iid = bytes.fromhex("4815080000002a02")

        hdr_other = b"\x04\x00\x01\x00\x02\x00" + other_player_iid + b"\x80\x83\x10\x00"
        hdr_mine = b"\x04\x00\x01\x00\x02\x00" + my_iid + b"\x80\x83\x10\x00"
        hdr_tpl = b"\x04\x00\x01\x00\x02\x00" + template_iid + b"\x80\x83\x10\x00"
        hdr_npc = b"\x04\x00\x01\x00\x02\x00" + npc_iid + b"\x80\x83\x10\x00"

        self.assertTrue(_is_other_online_player_sub_object(hdr_other, my_iid))
        self.assertFalse(_is_other_online_player_sub_object(hdr_mine, my_iid))
        self.assertFalse(_is_other_online_player_sub_object(hdr_tpl, my_iid))
        self.assertFalse(_is_other_online_player_sub_object(hdr_npc, my_iid))

    def test_extracted_stormreach_portals_and_character_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test_world.db"
            # The first lookup seeds a fresh save from the packaged zone catalog.
            self.assertEqual(
                lookup_zone_portal("the_harbor", "1c00000b100c1404", db_path=db_path),
                "the_marketplace",
            )
            self.assertEqual(
                lookup_zone_portal("the_marketplace", "16000004e0ec1204", db_path=db_path),
                "house_jorasco_enclave",
            )
            self.assertEqual(
                lookup_zone_portal("shipwreck_shore", "02000057c0581604", db_path=db_path),
                "the_grotto",
            )

            # Verify Character Delete (`0x22`) removes a saved entry cleanly.
            spec = CreatedCharacterSpec(
                name="TempHero",
                species_enum=0xA3,
                gender_enum=0x1000,
                entity_did=0x7002DFBA,
                class_did=0x7000000B,
            )
            iid = bytes.fromhex("f014080000002a02")
            blob = build_character_roster_34_payload(spec, char_iid=iid)
            save_roster_character("DDO_OFFLINE_SUB", iid, spec, blob, db_path=db_path)
            self.assertIsNotNone(load_roster_character_by_iid(iid, db_path=db_path))
            self.assertTrue(delete_roster_character(iid, db_path=db_path))
            self.assertIsNone(load_roster_character_by_iid(iid, db_path=db_path))

    def test_offline_ddo_store_url_redirect_and_live_delivery(self) -> None:
        import json
        from ddo_offline.ddo_login_flow import patch_world_config_store_url
        from ddo_offline.turbine_protocol import TurbineHandshakeHandler
        from ddo_offline.web_ui import OfflineWebRouter

        # 1. Verify BOTH `World_Webstore_BaseUrl` entries in `world_config_8107.bin` get rewritten cleanly!
        cfg_path = Path("data/world_config_8107.bin")
        raw_cfg = cfg_path.read_bytes()
        self.assertEqual(raw_cfg.count(b"\x16https://store.ddo.com/"), 2)
        patched = patch_world_config_store_url(raw_cfg, "http://127.0.0.1:8080/store/")
        self.assertEqual(patched.count(b"https://store.ddo.com/"), 0)
        self.assertEqual(patched.count(b"\x1chttp://127.0.0.1:8080/store/"), 3)
        self.assertIn(b"\x80\x6f\xa5\x00\x10\x01", patched)  # World_Webstore_IsSiteDown = True!

        # 2. Verify OfflineWebRouter serves GET /store/, POST /store/sso, /api/store/catalog, /buy & /history!
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "store_test.db"
            handler = TurbineHandshakeHandler(store_url="http://127.0.0.1:8080/store/", quiet=True)
            router = OfflineWebRouter(
                db_path=db_path,
                world_name="Offline Eberron",
                store_grant_handler=handler.grant_store_item,
            )
            res_get = router.handle_get("/store/?token=abc")
            assert res_get is not None
            self.assertEqual(res_get[0], 200)
            self.assertIn("DDO Store", res_get[2])

            res_post = router.handle_post("/store/sso", b"token=abc")
            assert res_post is not None
            self.assertEqual(res_post[0], 200)
            self.assertIn("DDO Store", res_post[2])

            cat_res = router.handle_get("/api/store/catalog?category=Featured")
            assert cat_res is not None
            cat_data = json.loads(cat_res[2])
            self.assertEqual(cat_data["points_balance"], 999999)
            self.assertGreaterEqual(len(cat_data["items"]), 4)

            buy_res = router.handle_post("/api/store/buy", json.dumps({"item_id": "supreme_tome_8"}).encode())
            assert buy_res is not None
            buy_data = json.loads(buy_res[2])
            self.assertTrue(buy_data["ok"])
            self.assertEqual(len(handler.pending_store_grants), 1)
            self.assertEqual(handler.pending_store_grants[0]["effect"], "supreme_tome")

            hist_res = router.handle_get("/api/store/history")
            assert hist_res is not None
            hist = json.loads(hist_res[2])
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["item_id"], "supreme_tome_8")

    def test_movement_decode_and_physics_ack_75_integration(self) -> None:
        from ddo_offline.world_combat import decode_c2s_move_byte

        # Verify exact 7-direction DDO movement vector decoding (`0x80 + fwd*15 + strafe`)
        self.assertEqual(decode_c2s_move_byte(0x80), (0.0, 0.0))     # Stop
        self.assertEqual(decode_c2s_move_byte(0xF8), (1.0, 0.0))     # Forward (W)
        self.assertEqual(decode_c2s_move_byte(0x08), (-1.0, 0.0))    # Backward (S)
        self.assertEqual(decode_c2s_move_byte(0x87), (0.0, 1.0))     # Strafe Right (E)
        self.assertEqual(decode_c2s_move_byte(0x79), (0.0, -1.0))    # Strafe Left (Q)
        self.assertEqual(decode_c2s_move_byte(0xFF), (1.0, 1.0))     # Forward+Right
        self.assertEqual(decode_c2s_move_byte(0xF1), (1.0, -1.0))    # Forward+Left

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        # Verify exact contiguous sub-channel counters scanned from grotto_zone_spawn.json.gz
        self.assertEqual(st.sub_seq_0440, 0x00AA)
        self.assertEqual(st.sub_seq_0240, 0x00DC)
        self.assertEqual(st.sub_seq_0340_05, 0x000D)

        # Feed live walking packet (`#05160`: yaw=0x83 South, move=0xf8 Forward) and verify position moves & checksum!
        start_y = st.pos_y
        move_sub = bytes.fromhex(
            "0340027004272e000056d74c0aaa6785419ab17b08aa67854101c1080000f8f8f8f8000000008383838383838383fcfcfcfc00000000"
        )
        ack_pkt = st.handle_movement_packet(s, move_sub)
        assert ack_pkt is not None
        self._assert_valid_world_packet(s, ack_pkt)
        self.assertLess(st.pos_y, start_y)  # Moved South along yaw 0x83!
        self.assertEqual(st.sub_seq_0340_05, 0x000E)

        # Feed a real large `27 80 9a` Jeets-interact movement packet (`+10` ticks) and verify tick does NOT corrupt!
        interact_27 = bytes.fromhex(
            "0340025a0427809a00830a80f1a9678541385c26efa967854101cb08000000f88f800000000100f1f1f1f1f1f1f1f1f2f2f2f200000000"
        )
        ack2 = st.handle_movement_packet(s, interact_27)
        assert ack2 is not None
        self._assert_valid_world_packet(s, ack2)
        self.assertEqual(st.last_physics_tick, 0x08CB)

        # Verify Jeets' 48-packet camp walk loads & repacks with valid checksums!
        from ddo_offline.ddo_world_flow import (
            PendingZoneTransfer,
            build_jeets_dialogue_step_packets,
            build_npc_script_entry_packet,
            load_jeets_walk_to_camp_entries,
        )

        walk_entries = load_jeets_walk_to_camp_entries()
        self.assertEqual(len(walk_entries), 48)
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
        )
        wpkt = build_npc_script_entry_packet(s, tr, walk_entries[0], combat_state=st)
        assert wpkt is not None
        self._assert_valid_world_packet(s, wpkt)
        j0, _ = build_jeets_dialogue_step_packets(s, tr, step=0, combat_state=st)
        self.assertEqual(len(j0), 1)
        self._assert_valid_world_packet(s, j0[0])
        self.assertEqual(st.sub_seq_0240, 0x00DE)  # Advanced cleanly from 0x00DC -> 0x00DD -> 0x00DE!

    def test_idle_movement_ack_never_deadlocks(self) -> None:
        """Standing idle (e.g. during Jeets dialogue) must still receive periodic 0x75 ACKs within 8 ticks
        and flush stale unacked ticks so DDO's ~30-tick prediction buffer never freezes movement!"""
        import struct

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)

        def make_idle_27(tick: int) -> bytes:
            body = bytearray(bytes.fromhex(
                "0340027004272e000056d74c0aaa6785419ab17b08aa67854101000000008080808000000000eaeaeaeaeaeaeaeafcfcfcfc00000000"
            ))
            struct.pack_into("<I", body, 8 + 18, tick)
            return bytes(body)

        # First idle tick emits an ACK immediately; then another arrives by tick +8 (well below DDO's ~30-tick cap!)
        ack0 = st.handle_movement_packet(s, make_idle_27(100))
        assert ack0 is not None
        self._assert_valid_world_packet(s, ack0)
        acks = 0
        for tk in range(102, 128, 2):
            p = st.handle_movement_packet(s, make_idle_27(tk))
            if p is not None:
                self._assert_valid_world_packet(s, p)
                acks += 1
        self.assertGreaterEqual(acks, 3)

        # Simulate client pausing with an unacked tick in flight -> proactive stale flush unlocks it!
        st.last_physics_tick = 200
        st.last_ack_tick = 194
        st.last_ack_wall = 100.0
        self.assertIsNone(st.build_pending_physics_ack_if_stale(s, now=100.5))
        stale_pkt = st.build_pending_physics_ack_if_stale(s, now=102.0)
        assert stale_pkt is not None
        self._assert_valid_world_packet(s, stale_pkt)
        self.assertEqual(st.last_ack_tick, 200)

    def test_jeets_all_seven_starter_weapons_mapped_and_swapped(self) -> None:
        """All 7 Jeets weapons must map to real entity + icon DIDs and cleanly swap/drop ammo."""
        import struct
        from ddo_offline.ddo_world_flow import (
            CAPTURED_BOLTS_DID,
            CAPTURED_CROSSBOW_DID,
            JEETS_WEAPON_GRANT_STEP,
            JEETS_WEAPON_MENU,
            PendingZoneTransfer,
            build_jeets_dialogue_step_packets,
            load_starter_weapon_map,
            resolve_jeets_weapon_choice,
        )

        wmap = load_starter_weapon_map()
        for idx, name in enumerate(JEETS_WEAPON_MENU):
            self.assertIn(name, wmap)
            self.assertIsNotNone(wmap[name]["did"], f"Missing DID for {name}")
            self.assertIsNotNone(wmap[name]["icon_did"], f"Missing icon DID for {name}")
            rname, rdid, rammo = resolve_jeets_weapon_choice(idx)
            self.assertEqual(rname, name)
            self.assertEqual(rdid, wmap[name]["did"])
            if "Bolts" in name or "Arrows" in name:
                self.assertIsNotNone(rammo)
            else:
                self.assertIsNone(rammo)

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=bytes.fromhex("e114080000002a02"),
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
        )
        # Pick Great Axe (melee): must contain Rusty Great Axe DID + icon DID and NO bolts!
        axe_pkts, _ = build_jeets_dialogue_step_packets(
            s, tr, step=JEETS_WEAPON_GRANT_STEP, combat_state=st, weapon_did=0x7000B8F0, ammo_did=None
        )
        blob = b"".join(axe_pkts)
        self.assertIn(struct.pack("<I", 0x7000B8F0), blob)
        self.assertIn(struct.pack("<I", 0x410051BB), blob)
        self.assertNotIn(struct.pack("<I", CAPTURED_CROSSBOW_DID), blob)
        self.assertNotIn(struct.pack("<I", CAPTURED_BOLTS_DID), blob)

        # Pick Longbow and Arrows (ranged): must contain Moldy Longbow + Arrows + both icons!
        bow_pkts, _ = build_jeets_dialogue_step_packets(
            s, tr, step=JEETS_WEAPON_GRANT_STEP, combat_state=st, weapon_did=0x70018C06, ammo_did=0x700033FA
        )
        bow_blob = b"".join(bow_pkts)
        self.assertIn(struct.pack("<I", 0x70018C06), bow_blob)
        self.assertIn(struct.pack("<I", 0x700033FA), bow_blob)
        self.assertIn(struct.pack("<I", 0x410050F8), bow_blob)
        self.assertIn(struct.pack("<I", 0x410022F0), bow_blob)

    def test_dat_icon_decoder_and_store_icon_endpoint(self) -> None:
        """Pure-stdlib surface decoder must emit valid PNGs for BGRA/BGR/DXT1/DXT5 and wire into /api/store/icon."""
        import struct
        from ddo_offline.dat_icons import (
            D3DFMT_A8R8G8B8,
            D3DFMT_DXT1,
            D3DFMT_DXT5,
            D3DFMT_R8G8B8,
            STORE_ITEM_ICON_DIDS,
            decode_surface_record_to_png,
        )

        # Synthetic 4x4 BGRA surface record -> valid 4x4 PNG
        bgra = b"\x10\x20\x30\xff" * 16
        rec_bgra = struct.pack("<IIIIII", 0x41000001, 14, 4, 4, D3DFMT_A8R8G8B8, len(bgra)) + bgra
        png1 = decode_surface_record_to_png(rec_bgra)
        assert png1 is not None and png1[:8] == b"\x89PNG\r\n\x1a\n"
        self.assertEqual(struct.unpack_from(">II", png1, 16), (4, 4))

        # Synthetic 4x4 BGR, DXT1, and DXT5 records
        bgr = b"\xaa\xbb\xcc" * 16
        rec_bgr = struct.pack("<IIIIII", 0x41000002, 14, 4, 4, D3DFMT_R8G8B8, len(bgr)) + bgr
        png2 = decode_surface_record_to_png(rec_bgr)
        assert png2 is not None and png2[:8] == b"\x89PNG\r\n\x1a\n"

        dxt1 = struct.pack("<HHI", 0xF800, 0x001F, 0x12345678)
        rec_dxt1 = struct.pack("<IIIIII", 0x41000003, 0, 4, 4, D3DFMT_DXT1, len(dxt1)) + dxt1
        png3 = decode_surface_record_to_png(rec_dxt1)
        assert png3 is not None and png3[:8] == b"\x89PNG\r\n\x1a\n"

        dxt5 = bytes([255, 0, 0, 0, 0, 0, 0, 0]) + dxt1
        rec_dxt5 = struct.pack("<IIIIII", 0x41000004, 0, 4, 4, D3DFMT_DXT5, len(dxt5)) + dxt5
        png4 = decode_surface_record_to_png(rec_dxt5)
        assert png4 is not None and png4[:8] == b"\x89PNG\r\n\x1a\n"

        # Verify every Store catalog item has a mapped official icon DID
        from ddo_offline.web_ui import OFFLINE_STORE_CATALOG

        for item in OFFLINE_STORE_CATALOG:
            self.assertIn(item["id"], STORE_ITEM_ICON_DIDS)

    def test_live_weapon_equip_unequip_and_dedup(self) -> None:
        """Verify live C->S Action_Unequip + Action_Equip (e.g. Moldy Quarterstaff) equips into Main Hand & 3D hands."""
        from ddo_offline.ddo_world_flow import (
            JEETS_GRANT_AMMO_IID,
            JEETS_GRANT_WEAPON_IID,
            JEETS_WEAPON_GRANT_STEP,
            PendingZoneTransfer,
            build_jeets_dialogue_step_packets,
        )
        from ddo_offline.world_combat import parse_equip_actions

        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        player_iid = bytes.fromhex("e114080000002a02")
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8,
            char_iid=player_iid,
            char_name="Fatecraft",
            entity_did=0x7002DFBA,
            gender_enum=0x2000,
            subscription="DDO_OFFLINE_SUB",
        )
        # Grant Moldy Quarterstaff (0x7000B8F1) via Jeets Step 6 and register it
        st.register_item(JEETS_GRANT_WEAPON_IID, 0x7000B8F1, "Quarterstaff")
        build_jeets_dialogue_step_packets(
            s, tr, step=JEETS_WEAPON_GRANT_STEP, combat_state=st, weapon_did=0x7000B8F1, ammo_did=None
        )
        self.assertEqual(st.entity_seqs[JEETS_GRANT_WEAPON_IID], 6)
        self.assertEqual(st.entity_0300_seqs[JEETS_GRANT_WEAPON_IID], 1)

        # Real live C->S packet body: Action_Unequip(37d5) + Action_Equip(d9db = Moldy Quarterstaff)
        c2s_equip = bytes.fromhex(
            "034002010127811600ac68f09890de8541808b129790de8541016c01000080808080000000015454545454545454fafafafa"
            "000000021094691e020009648e000000005a75442500705fc137d517b004002a036dd0000000008053450010018063560010"
            "e0ffffffff648cff658c5700d50d9542f4203d42f2d85b433e9c033f00000000000000001a945bbf039be114080000002a02"
            "648dd9db17b004002a03fee9969890de85411094691e020009648e000000005a75302500705fc1d9db17b004002a036dd000"
            "0000008053450010018063560010e0ffffffff648cff658c5700d50d9542f4203d42f2d85b433e9c033f0000000000000000"
            "1a945bbf039be114080000002a02648dd9db17b004002a03fee9969890de854100000000"
        )
        parsed = parse_equip_actions(c2s_equip)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0][0], 0x70002544)
        self.assertEqual(parsed[0][1], bytes.fromhex("37d517b004002a03"))
        self.assertEqual(parsed[1][0], 0x70002530)
        self.assertEqual(parsed[1][1], JEETS_GRANT_WEAPON_IID)

        eq_pkts = st.handle_equip_actions(s, player_iid, c2s_equip)
        self.assertGreaterEqual(len(eq_pkts), 1)
        for p in eq_pkts:
            self._assert_valid_world_packet(s, p)
        blob = b"".join(eq_pkts)
        # Main hand slot (0x40002000), CachedSlot_Weapon1 (0x4F8B), Staff stance (CL_HandRight=11, CL_CombatStyle=9), 3D attach!
        self.assertIn(bytes.fromhex("0007c700200040"), blob)
        self.assertIn(b"\x00\x4f\x8b" + JEETS_GRANT_WEAPON_IID, blob)
        self.assertIn(bytes.fromhex("004640000b"), blob)
        self.assertIn(bytes.fromhex("00463a0009"), blob)
        self.assertIn(b"\x03\x00\x02\x01\x00" + JEETS_GRANT_WEAPON_IID + b"\x53\x1b\x00", blob)
        self.assertEqual(st.equipped_weapon_iid, JEETS_GRANT_WEAPON_IID)

        # Ring-buffer re-transmission with same timestamp must deduplicate cleanly!
        self.assertEqual(st.handle_equip_actions(s, player_iid, c2s_equip), [])

        # Ammo equip (`0x700056D5`) equips into Ammo slot (`0x40008000`) + `Inventory_CachedSlot_Ammo` (`0x4F8D`)
        st.register_item(JEETS_GRANT_AMMO_IID, 0x700033FB, "Moldy Bolts")
        ammo_c2s = b"\x5a\x75\xd5\x56\x00\x70\x5f\xc1" + JEETS_GRANT_AMMO_IID + b"\x64\x8d" + JEETS_GRANT_AMMO_IID + b"\x11" * 8
        ammo_pkts = st.handle_equip_actions(s, player_iid, ammo_c2s)
        self.assertEqual(len(ammo_pkts), 1)
        self._assert_valid_world_packet(s, ammo_pkts[0])
        self.assertIn(bytes.fromhex("0007c700800040"), ammo_pkts[0])
        self.assertIn(b"\x00\x4f\x8d" + JEETS_GRANT_AMMO_IID, ammo_pkts[0])

    def test_smooth_movement_physics_and_ssg_velocity_flags(self) -> None:
        """Verify exact SSG 0x75 velocity flag bitmasks (0x0000/0x0200/0x0400/0x0600) & smooth start acceleration."""
        import struct
        from ddo_offline.world_combat import build_physics_ack_75_sub_object

        s_idle = build_physics_ack_75_sub_object(1, 10, 0x578C65DF, 48.0, 121.0, 208.5, 0x80, vx=0.0, vy=0.0)
        s_fwd = build_physics_ack_75_sub_object(2, 11, 0x578C65DF, 48.0, 121.0, 208.5, 0x80, vx=0.0, vy=6.93)
        s_str = build_physics_ack_75_sub_object(3, 12, 0x578C65DF, 48.0, 121.0, 208.5, 0x80, vx=-6.93, vy=0.0)
        s_diag = build_physics_ack_75_sub_object(4, 13, 0x578C65DF, 48.0, 121.0, 208.5, 0x80, vx=-4.9, vy=4.9)

        self.assertEqual(s_idle[6:10], bytes.fromhex("2d000000"))  # 45B, flags=0x0000
        self.assertEqual(s_fwd[6:10], bytes.fromhex("31000004"))   # 49B, flags=0x0400 (1 float vy)
        self.assertEqual(s_str[6:10], bytes.fromhex("31000002"))   # 49B, flags=0x0200 (1 float vx)
        self.assertEqual(s_diag[6:10], bytes.fromhex("35000006"))  # 53B, flags=0x0600 (2 floats vx, vy)

        # Verify smooth acceleration on tick 1 from rest (trapezoidal ramp ~0.19m instead of instant 0.693m jump)
        s = TurbineSession(channel="zone", endpoint=("127.0.0.1", 10548), session_id=2)
        s.seq_server = 2
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        start_y = st.pos_y
        # 1 moving tick at yaw=0x00 (due North, +Y)
        pkt_start = bytearray(bytes.fromhex(
            "0340027004272e000056d74c0aaa6785419ab17b08aa678541010a000000808080f8000000000000000000000000fcfcfcfc00000000"
        ))
        ack = st.handle_movement_packet(s, bytes(pkt_start))
        assert ack is not None
        self._assert_valid_world_packet(s, ack)
        step1_dy = st.pos_y - start_y
        self.assertGreater(step1_dy, 0.10)
        self.assertLess(step1_dy, 0.45)  # Smoothly ramped, not an instant 0.693m forward snap!
        # Forward-only ACK must use flags=0x0400 (not 0x0600 with zero vx!)
        self.assertIn(bytes.fromhex("7531000004"), ack)


if __name__ == "__main__":
    unittest.main()


class TestEquipResends(unittest.TestCase):
    def test_reequip_same_weapon_without_timestamp(self) -> None:
        import struct as _st
        from unittest import mock

        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.world_combat import LiveZoneCombatState

        iid = bytes.fromhex("1122334455667788")

        def act(did: int) -> bytes:
            return b"\x00" * 4 + b"\x5a\x75" + _st.pack("<I", did) + b"\x5f\xc1" + iid + b"\x00" * 20

        st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X")
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        clock = [1000.0]
        with mock.patch("ddo_offline.world_combat.time.time", lambda: clock[0]):
            out = []
            for did, dt in ((0x70002530, 0.0), (0x70002530, 0.3), (0x70002544, 1.0), (0x70002530, 1.5)):
                clock[0] += dt
                out.append(len(st.handle_equip_actions(sess, bytes(8), act(did))))
        self.assertGreater(out[0], 0)   # equip
        self.assertEqual(out[1], 0)     # ring-buffer resend ignored
        self.assertGreater(out[2], 0)   # unequip
        self.assertGreater(out[3], 0)   # equipping the same weapon again works


class TestCombatChannelSequences(unittest.TestCase):
    def test_monster_updates_use_their_own_channel_starting_at_zero(self) -> None:
        import random as _random
        import struct as _st

        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.world_combat import LiveZoneCombatState

        st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X", player_ac=1)
        mob_iid = bytes.fromhex("aabbccdd00112233")
        st.spawn_names[mob_iid] = (0x70001234, "Sahuagin Warrior")
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        sess.seq_server = 2
        chat0, sub0 = st.sub_seq_0240, st.sub_seq_0440
        st.handle_attack(sess, bytes(8), mob_iid, rng=_random.Random(3))
        # `04 00 <seq> <iid>` updates for a never-before-updated entity start at #0 and stay contiguous
        self.assertGreaterEqual(st.entity_seqs[mob_iid], 1)
        # Chat messages advance the `02 40` chat channel, not the player's `04 40` property channel
        self.assertGreater(st.sub_seq_0240, chat0)
        # ... which carries the swing's action script (props + bundles + hit effect) and IN_COMBAT
        self.assertLessEqual(st.sub_seq_0440 - sub0, 10)

    def test_entity_with_only_update_zero_continues_at_one(self) -> None:
        from ddo_offline.ddo_world_flow import inspect_zone_stream_state

        info = inspect_zone_stream_state("the_grotto")
        nxt = info["entity_next"]
        self.assertTrue(any(v == 1 for v in nxt.values()))


class TestMonsterBehaviour(unittest.TestCase):
    def _setup(self):
        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.world_combat import LiveZoneCombatState

        st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X", player_ac=10)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        sess.seq_server = 2
        mob_iid = bytes.fromhex("aabbccdd00112299")
        st.spawn_names[mob_iid] = (0x70001234, "Kobold")
        st.spawn_pos[mob_iid] = (st.pos_x, st.pos_y, st.pos_z)
        return st, sess, mob_iid

    def test_engaged_monster_attacks_on_its_own_timer(self) -> None:
        import random as _random

        from ddo_offline.world_combat import MONSTER_FIRST_SWING_SEC, MONSTER_SWING_SEC

        st, sess, mob_iid = self._setup()
        with unittest.mock.patch("ddo_offline.world_combat.time.time", return_value=1000.0):
            st.handle_attack(sess, bytes(8), mob_iid, rng=_random.Random(1))
        mob = st.monsters[mob_iid]
        if not mob.alive:
            self.skipTest("one-shot kill with this seed")
        self.assertTrue(mob.engaged)
        from ddo_offline.monster_ai import HIT_FRAME_SEC

        r = _random.Random(5)
        first = 1000.0 + MONSTER_FIRST_SWING_SEC
        self.assertEqual(st.tick(sess, now=first - 0.1, rng=r), [])
        self.assertTrue(st.tick(sess, now=first + 0.01, rng=r))  # the swing starts (it turns to face you)
        self.assertGreater(mob.strike_due, first)
        self.assertEqual(st.tick(sess, now=first + 0.01 + HIT_FRAME_SEC / 2, rng=r), [])  # mid-swing
        landed = st.tick(sess, now=first + 0.02 + HIT_FRAME_SEC, rng=r)  # the blow lands at its hit frame
        self.assertTrue(landed)
        self.assertEqual(mob.strike_due, 0.0)
        self.assertEqual(st.tick(sess, now=first + 0.5 + HIT_FRAME_SEC, rng=r), [])
        self.assertTrue(st.tick(sess, now=first + MONSTER_SWING_SEC + 0.02, rng=r))  # next swing

    def test_monster_leashes_and_heals_when_ignored_or_left_behind(self) -> None:
        import random as _random

        from ddo_offline.world_combat import MONSTER_LEASH_DIST, MONSTER_LEASH_SEC

        st, sess, mob_iid = self._setup()
        with unittest.mock.patch("ddo_offline.world_combat.time.time", return_value=1000.0):
            st.handle_attack(sess, bytes(8), mob_iid, rng=_random.Random(1))
        mob = st.monsters[mob_iid]
        if not mob.alive:
            self.skipTest("one-shot kill with this seed")
        mob.hp = 1
        st.tick(sess, now=1000.0 + MONSTER_LEASH_SEC + 1, rng=_random.Random(2))
        self.assertFalse(mob.engaged)
        self.assertEqual(mob.hp, mob.max_hp)

        # Running away also makes it give up
        with unittest.mock.patch("ddo_offline.world_combat.time.time", return_value=2000.0):
            st.handle_attack(sess, bytes(8), mob_iid, rng=_random.Random(1))
        st.pos_x += MONSTER_LEASH_DIST + 5
        st.tick(sess, now=2000.5, rng=_random.Random(2))
        self.assertFalse(mob.engaged)

    def test_monster_runs_to_player_then_swings(self) -> None:
        import random as _random

        from ddo_offline.ddo_world_flow import parse_entity_53
        from ddo_offline.world_combat import MONSTER_MELEE_RANGE, MONSTER_RUN_SPEED

        st, sess, mob_iid = self._setup()
        st.spawn_pos[mob_iid] = (st.pos_x + 20.0, st.pos_y, st.pos_z)
        with unittest.mock.patch("ddo_offline.world_combat.time.time", return_value=1000.0):
            st.handle_attack(sess, bytes(8), mob_iid, rng=_random.Random(1))
        mob = st.monsters[mob_iid]
        if not mob.alive:
            self.skipTest("one-shot kill with this seed")
        moves = []
        t = 1000.0
        for _ in range(20):
            t += 0.35
            for pkt in st.tick(sess, now=t, rng=_random.Random(4)):
                i = pkt.find(b"\x03\x00\x02")
                while i != -1:
                    if pkt[i + 13] == 0x53:
                        ln = int.from_bytes(pkt[i + 14 : i + 16], "little")
                        moves.append(parse_entity_53(pkt[i + 16 : i + 16 + ln]))
                    i = pkt.find(b"\x03\x00\x02", i + 1)
        running = [m for m in moves if m and "vx" in m]
        self.assertTrue(running, "monster should send run updates")
        self.assertAlmostEqual(running[0]["vx"], -MONSTER_RUN_SPEED, places=3)  # toward the player (-x)
        self.assertLessEqual(abs(mob.pos[0] - st.pos_x), MONSTER_MELEE_RANGE + 1e-6)
        self.assertFalse(mob.moving)

    def test_player_dies_then_is_revived(self) -> None:
        import random as _random

        from ddo_offline.ddo_world_flow import parse_physics_75
        from ddo_offline.world_combat import DEATH_RELEASE_SEC, LIFE_ALIVE, LIFE_DEAD

        st, sess, mob_iid = self._setup()
        mob = st._get_or_create_monster(mob_iid)
        mob.attack_bonus = 100  # always hits
        st.hp = 1
        st.last_tick_now = 500.0
        st._monster_counter_attack(mob, _random.Random(3))
        self.assertEqual(st.life_state, LIFE_DEAD)
        self.assertEqual(st.hp, 0)
        sub = st._ack75(10)
        ph = parse_physics_75(sub[8:])  # `03 40 05 <seq> 75 <len>` header is 8 bytes
        self.assertEqual(bytes(ph["trailer"])[10], 3)  # trailer byte 10 = life state (dead)
        self.assertEqual(st.tick(sess, now=500.0 + DEATH_RELEASE_SEC - 1), [])
        self.assertTrue(st.tick(sess, now=500.0 + DEATH_RELEASE_SEC + 0.1))
        self.assertEqual(st.life_state, LIFE_ALIVE)
        self.assertEqual(st.hp, st.max_hp)

    def test_heading_to_yaw_matches_live(self) -> None:
        from ddo_offline.world_combat import heading_to_yaw_byte

        # Live NPC update: velocity (11.30, -1.54) was sent with yaw byte 70
        self.assertLessEqual(abs(heading_to_yaw_byte(11.302642822265625, -1.543212890625) - 70), 1)

    def test_level_up_uses_real_xp_table(self) -> None:
        from ddo_offline.character_service import HEROIC_XP_TABLE

        st, sess, mob_iid = self._setup()
        st.xp = HEROIC_XP_TABLE[1] - 1
        mob = st._get_or_create_monster(mob_iid)
        mob.xp_reward = 1
        hp_before = st.max_hp
        st._finish_monster_kill(mob)
        self.assertEqual(st.level, 2)
        self.assertGreater(st.max_hp, hp_before)


class TestSavedProgress(unittest.TestCase):
    def test_progress_survives_zone_change_and_is_never_lowered(self) -> None:
        import tempfile
        from pathlib import Path

        from ddo_offline.character_service import HEROIC_XP_TABLE
        from ddo_offline.ddo_login_flow import (
            load_roster_progress,
            save_roster_character,
            update_roster_progress,
        )
        from ddo_offline.wire_properties import CreatedCharacterSpec
        from ddo_offline.world_combat import LiveZoneCombatState

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "ddo_offline.db"
            db.touch()
            iid = bytes.fromhex("e114080000002a02")
            save_roster_character("SUB", iid, CreatedCharacterSpec(name="Hero"), b"\x00", db_path=db)

            # Earn level 3 in one zone
            xp = HEROIC_XP_TABLE[2] + 50
            update_roster_progress(iid, 3, xp, 77, db_path=db)

            # Enter a new zone: fresh combat state is restored from the save
            st = LiveZoneCombatState(zone_slug="the_grotto", player_name="Hero", class_name="Fighter", max_hp=40, hp=40)
            st.apply_saved_progress(**load_roster_progress(iid, db_path=db))
            self.assertEqual((st.level, st.xp, st.gold), (3, xp, 77))
            self.assertGreater(st.max_hp, 40)
            self.assertEqual(st.hp, st.max_hp)

            # A stale level-1 state can no longer wipe the save
            update_roster_progress(iid, 1, 0, 77, db_path=db)
            prog = load_roster_progress(iid, db_path=db)
            self.assertEqual((prog["level"], prog["xp"]), (3, xp))


class TestPatrols(unittest.TestCase):
    def test_monster_walks_assigned_route_and_turns_back(self) -> None:
        from ddo_offline.turbine_protocol import TurbineSession
        from ddo_offline.world_combat import LiveMonster, LiveZoneCombatState

        st = LiveZoneCombatState(zone_slug="the_grotto", player_name="X")
        st.pos_x, st.pos_y = 10.0, 10.0  # patrols only run while the player is within 120 m
        mob = LiveMonster(iid=bytes(8), entity_did=0x70001234, name="Kobold", max_hp=10, hp=10, ac=10,
                          attack_bonus=1, damage_max=4, xp_reward=1, gold_reward=0, home=(1.0, 0.0, 0.0))
        far = LiveMonster(iid=bytes([1] * 8), entity_did=0x70001234, name="Kobold", max_hp=10, hp=10, ac=10,
                          attack_bonus=1, damage_max=4, xp_reward=1, gold_reward=0, home=(50.0, 50.0, 0.0))
        st.monsters = {mob.iid: mob, far.iid: far}
        route = [(0.0, 0.0, 0.0), (3.0, 0.0, 0.0)]
        self.assertEqual(st.assign_patrols([route]), 1)
        self.assertEqual(mob.patrol, route)
        self.assertIsNone(far.patrol)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=1)
        t = 1000.0
        xs = []
        for _ in range(12):
            st.tick(sess, now=t)
            xs.append(round(mob.pos[0], 2))
            t += 0.4
        self.assertGreater(max(xs), 2.5)          # reached the far node
        self.assertLess(xs[-1], max(xs))          # and is walking back
        self.assertFalse(mob.engaged)
