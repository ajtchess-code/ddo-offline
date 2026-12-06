from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import action_script, cellmesh, ddo_world_flow, rules
from ddo_offline.envcells import EnvCell
from ddo_offline.turbine_protocol import TurbineSession
from ddo_offline.wire_properties import CLASS_DID_INFO
from ddo_offline.world_combat import (
    ACTION_DEFENSIVE_FIGHTING,
    ACTION_SNEAK,
    COMBAT_STYLE_BOOL_PROP,
    LiveMonster,
    LiveZoneCombatState,
    _WEAPON_TYPE_STYLE,
)


def _decode_utf16le_strings(blob: bytes) -> str:
    out: list[str] = []
    cur: list[str] = []
    i = 0
    while i + 1 < len(blob):
        lo, hi = blob[i], blob[i + 1]
        if hi == 0 and 0x20 <= lo <= 0x7E:
            cur.append(chr(lo))
            i += 2
        else:
            if len(cur) >= 4:
                out.append("".join(cur))
            cur = []
            i += 1
    if len(cur) >= 4:
        out.append("".join(cur))
    return " | ".join(out)


def _make_session_and_state(
    *, class_did: int = 0x7000006F, class_name: str = "Paladin"
) -> tuple[TurbineSession, LiveZoneCombatState]:
    session = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50000), session_id=0x6666)
    session.seq_server = 40
    session.seq_client = 8
    session.zone_spawn_done = True
    session.zone_transfer = SimpleNamespace(
        char_iid=b"\xe2\x14\x08\x00\x00\x00\x66\x02",
        char_name="Aeloria",
        zone_slug="shipwreck_shore",
        class_did=class_did,
    )
    cs = LiveZoneCombatState(
        zone_slug="shipwreck_shore",
        player_name="Aeloria",
        class_name=class_name,
        level=1,
        hp=26,
        max_hp=26,
        sp=0,
        max_sp=0,
        player_ac=14,
        attack_bonus=4,
        gold=0,
        abilities={"STR": 16, "DEX": 10, "CON": 14, "INT": 10, "WIS": 12, "CHA": 14},
    )
    cs.class_did = class_did
    session.combat_state = cs
    return session, cs


class TestWeaponsStancesCollisionFixes(unittest.TestCase):
    def test_all_54_weapon_types_greataxe_equip_and_free_swing(self) -> None:
        # 1) Every Combat_WeaponType (excluding Shield/Undef/54 gap) resolves cleanly to a valid CL_CombatStyle
        for wtype in range(60):
            if wtype in _WEAPON_TYPE_STYLE:
                hr, cstyle, two_h, fin = _WEAPON_TYPE_STYLE[wtype]
                self.assertGreaterEqual(hr, 0)
                self.assertGreaterEqual(cstyle, 0)
                self.assertIsInstance(two_h, bool)
                self.assertIsInstance(fin, bool)

        # 2) Equipping Great Axe (0x7000B8F0) sets CL_HandRight=3, CL_CombatStyle=3, CombatStyle_Unarmed=0,
        # CombatStyle_Axe=1, Feat_IsTwoHandedFighting=1, and free swinging runs ATTACK_CHAIN_AXE!
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        piid = session.zone_transfer.char_iid
        axe_iid = b"\x53\xde\xed\x2b\x04\x00\x29\x03"
        cs.register_item(axe_iid, 0x7000B8F0, "Rusty Great Axe", slot_id=0x80000005, price=25)
        equip_frame = b"\x5a\x75" + struct.pack("<I", 0x70002530) + b"\x5f\xc1" + axe_iid
        eq_pkts = cs.handle_equip_actions(session, piid, equip_frame)
        raw_eq = b"".join(eq_pkts)

        # CL_HandRight = 3, CL_CombatStyle = 3
        self.assertIn(b"\x00\x46\x40\x00\x03", raw_eq)
        self.assertIn(b"\x00\x46\x3a\x00\x03", raw_eq)
        # CombatStyle_Unarmed (0x10008D00) = 0, CombatStyle_Axe (0x10008CF3) = 1, TwoHandedFighting = 1
        self.assertIn(b"\x00\x80\x00\x8d\x00\x10\x00", raw_eq)
        self.assertIn(b"\x00\x80\xf3\x8c\x00\x10\x01", raw_eq)
        self.assertIn(b"\x00\x80\x38\xa1\x00\x10\x01", raw_eq)
        self.assertEqual(cs.combat_style(), action_script.COMBAT_STYLE_AXE)

        swing_pkts = cs.handle_free_swing(session, piid)
        self.assertTrue(swing_pkts)
        self.assertIn(struct.pack("<I", action_script.ATTACK_CHAIN_AXE[0]), b"".join(swing_pkts))

        # 3) Dynamic template fallback for any unhardcoded weapon (e.g. +2 Greatsword)
        gs_iid = b"\xaa\xbb\xcc\xdd\x04\x00\x2a\x03"
        cs.register_item(gs_iid, 0x70099901, "+2 Greatsword", slot_id=0x80000006, price=200)
        fake_props = {"Combat_WeaponType": 11, "Combat_CriticalHitRange": 2, "Combat_CriticalHitMod": 2, "DamageValue": "2d6"}
        with patch("ddo_offline.templates.template_properties", return_value=fake_props):
            hr, cstyle, dmax, two_h, fin, enh, _nm = cs._resolve_weapon_style(0x70099901, "+2 Greatsword", 0x70002530)
        self.assertEqual((hr, cstyle, dmax, two_h, fin, enh), (14, action_script.COMBAT_STYLE_2H_SWORD, 12, True, False, 2))

    def test_paladin_character_sheet_class_sync(self) -> None:
        paladin_did = 0x7000006F
        paladin_lvl_pid = CLASS_DID_INFO[paladin_did][0]  # 0x10000755

        # 1) Stream patcher updates 02 40 .. 5e Character_PrimaryClass_Cache (Rogue 0x70000071 -> Paladin 0x7000006F)
        hdr_5e = bytes.fromhex("024001006f005e07")
        data_5e = bytes.fromhex("007f8871000070")
        _nh, nd = ddo_world_flow._patch_sub_object_for_player(
            hdr_5e, data_5e, b"\x11" * 8, 0x70000212, "Aeloria", 0x57, "SUB", class_did=paladin_did
        )
        self.assertEqual(nd, bytes.fromhex("007f886f000070"))

        # 2) Stream patcher updates 01 10 01 00 Character_RogueLevel (47 51 01) -> Character_PaladinLevel (47 55 01)
        hdr_frag = bytes.fromhex("0110010003040204")
        data_frag = bytes.fromhex("aabb475101ccdd")
        _fh, fd = ddo_world_flow._patch_sub_object_for_player(
            hdr_frag, data_frag, b"\x11" * 8, 0x70000212, "Aeloria", 0x57, "SUB", class_did=paladin_did
        )
        self.assertEqual(fd, bytes.fromhex("aabb475501ccdd"))

        # 3) build_player_stats_sync_packet clears recorded classes (Rogue/Sorcerer/Monk/Fighter) and sets Paladin
        session, cs = _make_session_and_state(class_did=paladin_did, class_name="Paladin")
        pkt = cs.build_player_stats_sync_packet(session)
        self.assertIn(b"\x00\x47\x51\x00", pkt)  # Character_RogueLevel cleared to 0
        self.assertIn(b"\x00\x47\x55\x01", pkt)  # Character_PaladinLevel set to 1
        self.assertIn(b"\x00\x46\xe1" + struct.pack("<I", paladin_did), pkt)  # Character_Class
        self.assertIn(b"\x00\x7f\x88" + struct.pack("<I", paladin_did), pkt)  # Character_PrimaryClass_Cache

    def test_sneak_and_defensive_fighting_wire_toggles(self) -> None:
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        piid = session.zone_transfer.char_iid

        # Sneak ON (cancel=False)
        on_pkts = cs.handle_client_action(session, piid, ACTION_SNEAK, None, cancel=False)
        raw_on = b"".join(on_pkts)
        self.assertTrue(cs.stealth_active)
        self.assertIn(b"\x00\x4e\x22\x01", raw_on)        # Movement_Sneak = 1
        self.assertIn(b"\x00\x63\xe9\x00\x00\x80\x3f", raw_on)  # StealthLevel = 1.0f
        self.assertIn(b"\x00\x80\xf4\x90\x00\x10\x01", raw_on)  # Being_Stealthy = 1
        self.assertIn(b"\x00\x5e\xef\x01", raw_on)        # Action@Player.m_nActionToggled = 1

        # Resend of Sneak ON is idempotent (empty)
        self.assertEqual(cs.handle_client_action(session, piid, ACTION_SNEAK, None, cancel=False), [])

        # Immediate Sneak OFF (cancel=True) works even within 0.8s!
        off_pkts = cs.handle_client_action(session, piid, ACTION_SNEAK, None, cancel=True)
        raw_off = b"".join(off_pkts)
        self.assertFalse(cs.stealth_active)
        self.assertIn(b"\x00\x4e\x22\x00", raw_off)       # Movement_Sneak = 0
        self.assertIn(b"\x00\x80\xf4\x90\x00\x10\x00", raw_off)  # Being_Stealthy = 0

        # Defensive Fighting ON & OFF emits 02 40 .. 5e private properties
        df_on = b"".join(cs.handle_client_action(session, piid, ACTION_DEFENSIVE_FIGHTING, None, cancel=False))
        self.assertTrue(cs.defensive_fighting)
        self.assertIn(b"\x02\x40\x01\x00", df_on)
        self.assertIn(b"\x00\x60\xf6\x01", df_on)         # Feat_DefensiveFighting_Active = 1
        self.assertIn(b"\x00\x80\xea\x74\x00\x10\x01", df_on)  # Feat_DefensiveStance_Active = 1
        self.assertIn(b"\x00\x80\xfc\x6d\x00\x10" + struct.pack("<f", 0.05), df_on)  # Effect_Armor_Class_Adjustment

        df_off = b"".join(cs.handle_client_action(session, piid, ACTION_DEFENSIVE_FIGHTING, None, cancel=True))
        self.assertFalse(cs.defensive_fighting)
        self.assertIn(b"\x00\x60\xf6\x00", df_off)
        self.assertIn(b"\x00\x80\xfc\x6d\x00\x10" + struct.pack("<f", 0.0), df_off)

    def test_move_item_channel_routing_and_chat_seq_preservation(self) -> None:
        session, cs = _make_session_and_state()
        seq_0440_before = cs.sub_seq_0440
        seq_0240_before = cs.sub_seq_0240

        # Unregistered zone-stream starter item (like Lesser Heart of Wood) -> channel 04 00 01 00!
        heart_iid = b"\x88\x77\x66\x55\x04\x00\x29\x03"
        cs.entity_channels[heart_iid] = 1
        mv_heart = cs.move_item_slot(heart_iid, 0x80000012)
        raw_heart = b"".join(mv_heart)
        self.assertIn(b"\x04\x00\x01\x00", raw_heart)
        self.assertNotIn(b"\x04\x00\x02\x00", raw_heart)
        # RPC sub-objects did NOT corrupt sub_seq_0440, and advanced sub_seq_0240 by 2 (0x8B9C + 0x83A1)
        self.assertEqual(cs.sub_seq_0440, seq_0440_before)
        self.assertEqual(cs.sub_seq_0240, seq_0240_before + 2)
        self.assertIn(b"\x00\x07\x00\xa1\x83", raw_heart)  # 0x83A1/0x07 inventory UI refresh

        # Store-delivered item -> channel 04 00 02 00!
        potion_iid = b"\x01\x00\x00\x00\x04\x00\x2a\x03"
        cs.register_item(potion_iid, 0x70001234, "Potion of Cure Light Wounds", slot_id=0x80000005, price=20)
        mv_pot = b"".join(cs.move_item_slot(potion_iid, 0x80000007))
        self.assertIn(b"\x04\x00\x02\x00", mv_pot)

    def test_dungeon_sloped_wall_low_obstacle_and_shoulder_collision(self) -> None:
        # Build a room with a flat floor (0..10m, z=0), a sloped 45-degree wall (|nz|~0.55) at x=5,
        # and a low 0.45m high obstacle barrier at y=5.
        verts = [
            # Floor quad y in [0..4], x in [0..10], z=0
            (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0),
            # Sloped wall (~56 deg, |nz|~0.55 < WALL_MAX_NZ 0.68) at x=5..6
            (5.0, 0.0, 0.0), (5.0, 4.0, 0.0), (6.0, 4.0, 1.5), (6.0, 0.0, 1.5),
            # Low vertical wall/barrier (z=0..0.45) at x=2..3, y=6
            (1.0, 6.0, 0.0), (4.0, 6.0, 0.0), (4.0, 6.0, 0.45), (1.0, 6.0, 0.45),
        ]
        tris = [
            (0, 1, 2), (0, 2, 3),        # floor
            (4, 5, 6), (4, 6, 7),        # sloped wall (previously missed by WALL_MAX_NZ=0.3!)
            (8, 9, 10), (8, 10, 11),     # low obstacle (previously missed by BODY_HEIGHTS=(0.7, 1.4)!)
        ]
        mesh = cellmesh.CellMesh(did=0x01000001, vertices=verts, triangles=tris)
        room = EnvCell(cell=2, cell_word=0x0000011B, x=0.0, y=0.0, z=0.0, rotation=(1.0, 0.0, 0.0, 0.0), mesh_did=0x01000001)
        floor = cellmesh.DungeonFloor.build([room], {0x01000001: mesh})
        zd = cellmesh.ZoneDungeon(floor, region=1, on_floor=1.0, samples=20)

        # Walking through sloped wall at x=5 is blocked
        self.assertTrue(floor.wall_between(4.5, 2.0, 5.2, 2.0, 0.0))
        cdx, cdy = zd.clip_move(4.5, 2.0, 0.0, 0.8, 0.4)
        self.assertEqual(cdx, 0.0)
        self.assertEqual(cdy, 0.4)  # slides along y instead of punching through x=5

        # Walking through low 0.45m obstacle at y=6 is blocked by BODY_HEIGHTS[0] = 0.35m
        self.assertTrue(floor.wall_between(2.5, 5.5, 2.5, 6.2, 0.0))

        # Walking off walkable dungeon floor (x > 10) while on ground is blocked
        cdx2, _cdy2 = zd.clip_move(9.8, 1.0, 0.0, 0.6, 0.0, airborne=False)
        self.assertEqual(cdx2, 0.0)


if __name__ == "__main__":
    unittest.main()
