from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline.chat_commands import dispatch_say_command
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.world_combat import SLOT_BACKPACK_BASE, LiveZoneCombatState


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


def _make_session_and_state(zone_slug: str = "korthos_village") -> tuple[TurbineSession, LiveZoneCombatState]:
    session = TurbineSession(channel="zone", endpoint=("127.0.0.1", 50000), session_id=0x3333)
    session.seq_server = 10
    session.seq_client = 2
    session.zone_spawn_done = True
    session.zone_transfer = SimpleNamespace(
        char_iid=b"\xe2\x14\x08\x00\x00\x00\x3b\x02",
        char_name="Aria",
        zone_slug=zone_slug,
    )
    cs = LiveZoneCombatState(
        zone_slug=zone_slug,
        player_name="Aria",
        class_name="Cleric",
        level=2,
        hp=22,
        max_hp=30,
        sp=80,
        max_sp=110,
        player_ac=16,
        attack_bonus=3,
        gold=125,
        abilities={"STR": 12, "DEX": 10, "CON": 14, "INT": 10, "WIS": 16, "CHA": 12},
    )
    session.combat_state = cs
    return session, cs


class TestChatCommands(unittest.TestCase):
    def test_info_commands(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        cs.register_item(
            b"\x01\x00\x00\x00\x04\x00\x3b\x03",
            0x70001001,
            "Starter Mace",
            slot_id=SLOT_BACKPACK_BASE | 1,
            price=40,
        )
        cs.spawn_names[b"\x01\x00\x00\x00\x00\x00\x00\x01"] = (0x7000A001, "Jeets Shimis")

        help_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!help")))
        self.assertIn("!stats", help_txt)
        self.assertIn("!resetap", help_txt)

        zones_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!zones")))
        self.assertIn("korthos", zones_txt)
        self.assertIn("harbor", zones_txt)

        stats_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!stats")))
        self.assertIn("Aria Lv2 Cleric", stats_txt)
        self.assertIn("Gold 125", stats_txt)

        saves_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!saves")))
        self.assertIn("Fortitude", saves_txt)
        self.assertIn("Effective AC", saves_txt)

        inv_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!inv")))
        self.assertIn("Starter Mace", inv_txt)

        buffs_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!buffs")))
        self.assertTrue(len(buffs_txt) > 0)

        quest_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!quest")))
        self.assertIn("No active scripted quest", quest_txt)

        with patch("ddo_offline.areas.catalog", return_value=[]):
            places_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!places")))
        self.assertIn("Jeets Shimis", places_txt)

    def test_mark_rest_levelup_resetap_and_reward(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        marks: list[str] = []
        handler.marker_writer = marks.append

        mark_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!mark boss room")))
        self.assertEqual(marks, ["boss room"])
        self.assertIn("Marked the capture log: boss room", mark_txt)

        rest_pkts = dispatch_say_command(handler, session, cs, "!rest")
        self.assertGreater(len(rest_pkts), 0)
        self.assertEqual(cs.hp, cs.max_hp)
        self.assertEqual(cs.sp, cs.max_sp)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "offline.db"
            with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", db):
                cs.xp = 10000
                lvl_pkts = dispatch_say_command(handler, session, cs, "!levelup")
                self.assertGreaterEqual(cs.level, 3)
                self.assertIn("[Trainer]", _decode_utf16le_strings(b"".join(lvl_pkts)))

                reset_pkts = dispatch_say_command(handler, session, cs, "!resetap")
                self.assertGreater(len(reset_pkts), 0)

                rew_txt = _decode_utf16le_strings(b"".join(dispatch_say_command(handler, session, cs, "!reward")))
                self.assertIn("No unclaimed quest rewards pending", rew_txt)

    def test_tp_handoff_and_unknown_zone(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        handoffs: list[tuple[str, str]] = []

        dispatch_say_command(
            handler,
            session,
            cs,
            "!tp harbor",
            trigger_zone_handoff=lambda slug, reason: handoffs.append((slug, reason)),
        )
        self.assertEqual(len(handoffs), 1)
        self.assertEqual(handoffs[0][0], "the_harbor")

        with patch("ddo_offline.areas.prepare_area_zone", return_value=None):
            unk_txt = _decode_utf16le_strings(
                b"".join(dispatch_say_command(handler, session, cs, "!tp nonexistent_zone_xyz"))
            )
        self.assertIn("Unknown zone", unk_txt)

    def test_plain_say_relays_with_filter_and_none_combat_state(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, _cs = _make_session_and_state()
        peer, _peer_cs = _make_session_and_state()
        peer.session_id = 0x4444
        peer.endpoint = ("127.0.0.1", 50001)
        peer.zone_transfer.char_iid = b"\xe2\x14\x08\x00\x00\x00\x4c\x02"
        peer.zone_transfer.char_name = "Bram"
        handler.sessions_by_id[session.session_id] = session
        handler.sessions_by_id[peer.session_id] = peer

        replies = dispatch_say_command(handler, session, None, "Hello adventurers!")
        self.assertEqual(replies, [])
        self.assertEqual(len(handler.coop_outbound), 1)
        self.assertIn("Hello adventurers!", _decode_utf16le_strings(handler.coop_outbound[0][2]))

        self.assertEqual(dispatch_say_command(handler, session, None, "!stats"), [])


if __name__ == "__main__":
    unittest.main()
