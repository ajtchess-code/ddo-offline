from __future__ import annotations

import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ddo_offline import npc_conversations
from ddo_offline.graphics_records import TabooFilter, TabooListMeta
from ddo_offline.name_validation import NameValidator
from ddo_offline.spells import SpellInfo
from ddo_offline.store_delivery import build_store_delivery, use_store_item
from ddo_offline.turbine_protocol import TurbineHandshakeHandler, TurbineSession
from ddo_offline.vendors import StockItem, Vendor
from ddo_offline.world_combat import (
    DEFAULT_SPELL_COOLDOWN_SEC,
    OUT_OF_COMBAT_REGEN_SEC,
    SLOT_BACKPACK_BASE,
    LiveMonster,
    LiveZoneCombatState,
)


def _decode_utf16le_strings(blob: bytes) -> str:
    """Extract readable ASCII-range UTF-16LE runs from wire packets for chat assertions."""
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
    session = TurbineSession(channel="WORLD", endpoint=("127.0.0.1", 50000), session_id=0x1234)
    session.seq_server = 10
    session.seq_client = 5
    session.zone_transfer = SimpleNamespace(
        char_iid=b"\xe1\x14\x08\x00\x00\x00\x2a\x02",
        char_name="Aelindra",
        zone_slug=zone_slug,
    )
    cs = LiveZoneCombatState(
        zone_slug=zone_slug,
        player_name="Aelindra",
        class_name="Wizard",
        level=3,
        hp=20,
        max_hp=40,
        sp=50,
        max_sp=100,
        player_ac=14,
        attack_bonus=2,
        gold=200,
        abilities={"STR": 12, "DEX": 12, "CON": 14, "INT": 18, "WIS": 10, "CHA": 10},
    )
    session.combat_state = cs
    return session, cs


class TestPart3Gameplay(unittest.TestCase):
    def test_backpack_allocation_inventory_and_sell(self) -> None:
        _, cs = _make_session_and_state()
        sword_iid = b"\x01\x00\x00\x00\x04\x00\x2a\x03"
        pot_iid = b"\x02\x00\x00\x00\x04\x00\x2a\x03"
        gem_iid = b"\x03\x00\x00\x00\x04\x00\x2a\x03"

        cs.equipped_weapon_iid = sword_iid
        cs.register_item(sword_iid, 0x70001111, "Starter Longsword", slot_id=SLOT_BACKPACK_BASE | 5, price=100)
        slot_pot = cs._alloc_backpack_slot(pot_iid)
        cs.register_item(pot_iid, 0x70002222, "Potion of Cure Light Wounds", slot_id=slot_pot, price=50)
        slot_gem = cs._alloc_backpack_slot(gem_iid)
        cs.register_item(gem_iid, 0x70003333, "Sunstone Gem", slot_id=slot_gem, price=80)

        # Allocated slots must be distinct and skip occupied slot 5
        self.assertEqual(slot_pot, SLOT_BACKPACK_BASE | 6)
        self.assertEqual(slot_gem, SLOT_BACKPACK_BASE | 7)

        lines = "\n".join(cs.inventory_lines())
        self.assertIn("Gold: 200 gp", lines)
        self.assertIn("Starter Longsword", lines)
        self.assertIn("[EQUIPPED]", lines)
        self.assertIn("Potion of Cure Light Wounds", lines)
        self.assertIn("sell 25 gp", lines)

        # Cannot sell equipped weapon
        self.assertIsNone(cs.sell_item("Starter Longsword"))
        self.assertIsNone(cs.sell_item("1"))
        self.assertEqual(cs.gold, 200)

        # Sell potion by name substring -> frees slot 6 and awards 25 gp
        sold = cs.sell_item("cure light")
        self.assertIsNotNone(sold)
        assert sold is not None
        self.assertEqual(sold, (pot_iid, "Potion of Cure Light Wounds", 25))
        self.assertEqual(cs.gold, 225)
        self.assertNotIn(slot_pot, cs.backpack_slots)

        # Next allocation reuses freed lowest slot (slot 6)
        new_iid = b"\x04\x00\x00\x00\x04\x00\x2a\x03"
        self.assertEqual(cs._alloc_backpack_slot(new_iid), slot_pot)

        # Sell remaining gem by 1-based index (#2, since sword is #1 and gem is #2)
        sold2 = cs.sell_item("2")
        self.assertEqual(sold2, (gem_iid, "Sunstone Gem", 40))
        self.assertEqual(cs.gold, 265)

    def test_store_delivery_records_name_price_slot_and_cleanup(self) -> None:
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        subs = build_store_delivery(
            cs,
            0x70001234,
            session.zone_transfer.char_iid,
            1234.5,
            effect=("gold", 50, "Pouch of Coins"),
            item_name="Pouch of Coins",
            price=40,
        )
        self.assertTrue(len(subs) >= 3)
        iid = next(iter(cs.registered_items))
        self.assertEqual(cs.registered_items[iid], (0x70001234, "Pouch of Coins"))
        self.assertEqual(cs.item_prices[iid], 40)
        self.assertIn(iid, cs.backpack_slots.values())

        used = use_store_item(cs, iid)
        self.assertIsNotNone(used)
        assert used is not None
        self.assertEqual(used[0], ("gold", 50, "Pouch of Coins"))
        self.assertNotIn(iid, cs.registered_items)
        self.assertNotIn(iid, cs.item_prices)
        self.assertNotIn(iid, cs.backpack_slots.values())

    def test_timed_buffs_combat_math_and_expiration(self) -> None:
        session, cs = _make_session_and_state()
        now = 1000.0
        base_ac = cs.effective_ac(now)
        base_atk = cs._attack_bonus_for(ranged=False, now=now)

        cs.apply_buff("Mage Armor", "ac", 4, 30.0, now=now)
        cs.apply_buff("Cat's Grace", "dex", 4, 30.0, now=now)  # +2 DEX mod -> +2 AC
        cs.apply_buff("Heroism", "attack", 2, 30.0, now=now)
        cs.apply_buff("Divine Favor", "damage", 3, 30.0, now=now)

        self.assertEqual(cs.effective_ability("DEX", now), 16)
        self.assertEqual(cs.effective_ac(now), base_ac + 6)
        self.assertEqual(cs._attack_bonus_for(ranged=False, now=now), base_atk + 2)
        self.assertIn("Mage Armor", "\n".join(cs.buff_lines(now)))

        # Monster counter-attack uses effective_ac (20), not base player_ac (14)
        cs.last_tick_now = now
        mob = LiveMonster(
            iid=b"\xaa" * 8,
            entity_did=0x70001111,
            name="Kobold",
            max_hp=10,
            hp=10,
            ac=10,
            attack_bonus=0,
            damage_max=4,
            xp_reward=10,
            gold_reward=5,
        )

        class _FixedRoll:
            def randint(self, a: int, b: int) -> int:
                return 16  # 16 >= 14 (base AC), but 16 < 20 (effective AC) -> miss!

        subs = cs._monster_counter_attack(mob, _FixedRoll())  # type: ignore[arg-type]
        self.assertIn("misses", _decode_utf16le_strings(b"".join(subs)))
        self.assertIn("vs AC 20", _decode_utf16le_strings(b"".join(subs)))

        # Tick past expiration -> buffs expire and emit chat notifications
        pkts = cs.tick(session, now=now + 35.0)
        self.assertEqual(len(cs.active_buffs), 0)
        self.assertEqual(cs.effective_ac(now + 35.0), base_ac)
        chat = _decode_utf16le_strings(b"".join(pkts))
        self.assertIn("Mage Armor", chat)
        self.assertIn("has worn off", chat)

    def test_spell_cast_buff_cooldown_and_heal(self) -> None:
        session, cs = _make_session_and_state()
        assert session.zone_transfer is not None
        player_iid = session.zone_transfer.char_iid

        buff_spell = SpellInfo(
            did=0x7000AAAA,
            name="Mage Armor",
            level=1,
            harmful=False,
            sp_cost=10,
            dice="",
            base_bonus=0,
            level_bonus=0,
            level_interval=0,
            max_caster_level=5,
        )
        heal_spell = SpellInfo(
            did=0x7000BBBB,
            name="Cure Light Wounds",
            level=1,
            harmful=False,
            sp_cost=10,
            dice="1d8",
            base_bonus=2,
            level_bonus=1,
            level_interval=1,
            max_caster_level=5,
        )

        def fake_spell_info(did: int, _cls: int = 0):
            return {buff_spell.did: buff_spell, heal_spell.did: heal_spell}.get(did)

        with patch("ddo_offline.spells.spell_info", side_effect=fake_spell_info):
            # 1) First cast activates Mage Armor (+4 AC) and costs 10 SP
            pkts1 = cs.handle_spell_cast(session, player_iid, buff_spell.did, b"", now=500.0)
            self.assertEqual(cs.sp, 40)
            self.assertEqual(cs.effective_ac(500.0), 18)
            self.assertIn("[Buff] Mage Armor active", _decode_utf16le_strings(b"".join(pkts1)))

            # 2) Immediate recast hits cooldown and does NOT deduct SP
            pkts2 = cs.handle_spell_cast(session, player_iid, buff_spell.did, b"", now=500.5)
            self.assertEqual(cs.sp, 40)
            self.assertIn("recharging", _decode_utf16le_strings(b"".join(pkts2)))

            # 3) Cast after cooldown succeeds
            pkts3 = cs.handle_spell_cast(
                session, player_iid, buff_spell.did, b"", now=500.0 + DEFAULT_SPELL_COOLDOWN_SEC + 0.1
            )
            self.assertEqual(cs.sp, 30)
            self.assertIn("[Buff] Mage Armor active", _decode_utf16le_strings(b"".join(pkts3)))

            # 4) Healing spell heals HP instead of creating a buff
            hp_before = cs.hp
            pkts4 = cs.handle_spell_cast(session, player_iid, heal_spell.did, b"", rng=random.Random(7), now=505.0)
            self.assertGreater(cs.hp, hp_before)
            self.assertIn("restored", _decode_utf16le_strings(b"".join(pkts4)))

    def test_out_of_combat_passive_regeneration(self) -> None:
        session, cs_hub = _make_session_and_state(zone_slug="korthos_village")
        cs_hub.hp = 10
        cs_hub.sp = 10
        # First tick initializes last_regen_ts
        cs_hub.tick(session, now=100.0)
        self.assertEqual(cs_hub.hp, 10)
        self.assertEqual(cs_hub.sp, 10)

        # After OUT_OF_COMBAT_REGEN_SEC in hub zone -> regenerates HP & SP
        pkts = cs_hub.tick(session, now=100.0 + OUT_OF_COMBAT_REGEN_SEC)
        self.assertTrue(len(pkts) >= 1)
        hub_hp_gain = cs_hub.hp - 10
        hub_sp_gain = cs_hub.sp - 10
        self.assertGreater(hub_hp_gain, 0)
        self.assertGreater(hub_sp_gain, 0)

        # In a dungeon zone, regen is slower than hub
        session_d, cs_dung = _make_session_and_state(zone_slug="heytons_rest")
        cs_dung.hp = 10
        cs_dung.sp = 10
        cs_dung.tick(session_d, now=100.0)
        cs_dung.tick(session_d, now=100.0 + OUT_OF_COMBAT_REGEN_SEC)
        self.assertGreater(cs_dung.hp, 10)
        self.assertLessEqual(cs_dung.hp - 10, hub_hp_gain)

        # While engaged in combat, passive regen does NOT fire
        hp_mid = cs_dung.hp
        sp_mid = cs_dung.sp
        mob = LiveMonster(
            iid=b"\xbb" * 8,
            entity_did=0x70001111,
            name="Sahuagin",
            max_hp=20,
            hp=20,
            ac=10,
            attack_bonus=2,
            damage_max=6,
            xp_reward=25,
            gold_reward=10,
            engaged=True,
            pos=[cs_dung.pos_x, cs_dung.pos_y, cs_dung.pos_z],
            home=(cs_dung.pos_x, cs_dung.pos_y, cs_dung.pos_z),
            last_player_hit_ts=100.0 + 3 * OUT_OF_COMBAT_REGEN_SEC,
            next_swing_ts=9999.0,
        )
        cs_dung.monsters[mob.iid] = mob
        cs_dung.tick(session_d, now=100.0 + 3 * OUT_OF_COMBAT_REGEN_SEC)
        self.assertEqual(cs_dung.hp, hp_mid)
        self.assertEqual(cs_dung.sp, sp_mid)

    def test_npc_service_fallback_vendor_healer_trainer(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        session, cs = _make_session_and_state()
        cs.hp = 5
        cs.sp = 5

        healer_iid = b"\x11\x00\x00\x00\x04\x00\x2a\x03"
        trainer_iid = b"\x22\x00\x00\x00\x04\x00\x2a\x03"
        vendor_iid = b"\x33\x00\x00\x00\x04\x00\x2a\x03"
        cs.spawn_names[healer_iid] = (0x70090001, "Brother Malakor")
        cs.spawn_names[trainer_iid] = (0x70090002, "Wizard Trainer")
        cs.spawn_names[vendor_iid] = (0x70090003, "Roderick the Merchant")

        fake_vendor = Vendor(
            template=0x70090003,
            name="Roderick the Merchant",
            stock=[StockItem(template=0x70005555, name="Minor Healing Potion", quantity=1, value=20, price=20)],
        )

        with patch("ddo_offline.templates.template_properties", return_value={}), patch(
            "ddo_offline.vendors.vendor_for",
            side_effect=lambda did: fake_vendor if did == 0x70090003 else None,
        ):
            self.assertEqual(npc_conversations.npc_service_kind(0x70090001, "Brother Malakor"), "healer")
            self.assertEqual(npc_conversations.npc_service_kind(0x70090002, "Wizard Trainer"), "trainer")
            self.assertEqual(npc_conversations.npc_service_kind(0x70090003, "Roderick the Merchant"), "vendor")
            self.assertIsNone(npc_conversations.npc_service_kind(0x70090004, "Townsperson"))

            # Healer restores HP & SP to full
            h_pkts = handler._start_npc_conversation(session, cs, healer_iid)
            self.assertEqual(cs.hp, cs.max_hp)
            self.assertEqual(cs.sp, cs.max_sp)
            self.assertIn("[Service] Brother Malakor", _decode_utf16le_strings(b"".join(h_pkts)))

            # Trainer displays level, class, XP, and AP
            t_pkts = handler._start_npc_conversation(session, cs, trainer_iid)
            t_text = _decode_utf16le_strings(b"".join(t_pkts))
            self.assertIn("[Trainer] Wizard Trainer", t_text)
            self.assertIn("Level 3 Wizard", t_text)

            # Vendor greeting shows item count and commands
            v_pkts = handler._start_npc_conversation(session, cs, vendor_iid)
            v_text = _decode_utf16le_strings(b"".join(v_pkts))
            self.assertIn("[Shop] Roderick the Merchant", v_text)
            self.assertIn("!sell", v_text)

            # Vendor !buy and !sell full roundtrip (with isolated DB)
            session.active_target_iid = vendor_iid
            with tempfile.TemporaryDirectory() as tmp:
                with patch("ddo_offline.ddo_login_flow.DEFAULT_DB_PATH", Path(tmp) / "test.db"):
                    buy_pkts = handler._vendor_command(session, cs, "!buy Minor Healing Potion")
                    self.assertEqual(cs.gold, 180)
                    self.assertIn("Bought Minor Healing Potion", _decode_utf16le_strings(b"".join(buy_pkts)))

                    sell_pkts = handler._vendor_command(session, cs, "!sell Minor Healing")
                    self.assertEqual(cs.gold, 190)  # +10 gp (half of 20)
                    self.assertEqual(len(sell_pkts), 2)  # item removal packet + chat confirmation
                    self.assertIn("Sold Minor Healing Potion", _decode_utf16le_strings(b"".join(sell_pkts)))

    def test_handler_name_validator_and_chat_filtering(self) -> None:
        handler = TurbineHandshakeHandler(quiet=True)
        nv = handler._name_validator()
        self.assertIsInstance(nv, NameValidator)

        # Verify taboo chat filter replaces bad words cleanly
        tf = TabooFilter(
            did=0x0EBADA55,
            lists=(TabooListMeta("chat", 1, 0),),
            sections=(("vulgar_chat.txt", ("badword",)),),
        )
        handler._cached_name_validator = NameValidator(taboo_filter=tf)
        self.assertEqual(handler._name_validator().filter_chat_text("Watch badword here"), "Watch ******* here")

    def test_dialogue_flow_lines_live_dat_if_installed(self) -> None:
        ddo_dir = Path(r"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online")
        if not (ddo_dir / "client_gamelogic.dat").exists():
            self.skipTest("DDO install not present")

        prev = npc_conversations._DDO_DIR
        npc_conversations._DDO_DIR = ddo_dir
        try:
            # Verify any known 0x0C graph resolves cleanly without requiring dndclient64.exe
            if npc_conversations.NPC_GRAPHS:
                sample_gid = next(iter(npc_conversations.NPC_GRAPHS.values()))
                lines = npc_conversations.dialogue_flow_lines(sample_gid)
                self.assertIsInstance(lines, list)
                self.assertGreater(len(lines), 0)
        finally:
            npc_conversations._DDO_DIR = prev


if __name__ == "__main__":
    unittest.main()
