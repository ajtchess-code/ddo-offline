"""The recorded Grotto quest script plays through from start to finish."""

from __future__ import annotations

import gzip
import json
import unittest
from pathlib import Path

import struct
import time

from ddo_offline.ddo_world_flow import (
    GROTTO_DUNGEON_SLUG,
    PendingZoneTransfer,
    build_npc_script_entry_packet,
    split_world_packet,
)
from ddo_offline.quest_script import QuestScriptRunner, make_runner
from ddo_offline.turbine_protocol import TurbineHeader, TurbineSession

from ddo_offline.world_combat import LiveZoneCombatState

DATA = Path(__file__).resolve().parents[1] / "data"


def _play_through(runner: QuestScriptRunner) -> tuple[list[dict], int]:
    now = 1000.0
    sent: list[dict] = []
    xp = 0
    for beat in runner.beats:
        now += 5.0
        if beat["kind"] == "use":
            ev = runner.on_use(beat["iid"], now, position=beat.get("pos"))
        elif beat["kind"] == "area":
            ev = runner.on_position(*beat["pos"], now)
        elif beat["kind"] == "request":
            ev = runner.on_request(bytes.fromhex(beat["pattern"]) + bytes(12), now)
        elif beat["kind"] == "kills":
            ev = None
            for iid in beat["iids"]:
                ev = runner.on_kill(iid, now)
        else:  # conversation: open, click through every window, then the closing click
            ev = runner.on_use(beat["npc"], now)
            sent += ev.entries
            if beat["id"] == "cellimas_intro":
                clicks = [(1, 29), (-1, 7)]
            elif beat["id"] == "cellimas_end":
                clicks = [(-1, 7), (-1, 7)]
            else:
                clicks = [(None, None)] * len(beat.get("groups") or [])
            for value, dialog in clicks:
                ev = runner.on_dialogue_click(now, value, dialog)
                sent += ev.entries
                xp += ev.xp
            if ev.reward_offer:
                ev = runner.on_grotto_reward_claim(now)
                sent += ev.entries
                xp += ev.xp
            continue
        sent += ev.entries
        xp += ev.xp
        now += 20.0
        sent += runner.poll(now).entries
    sent += runner.poll(now + 60).entries
    return sent, xp


@unittest.skipUnless((DATA / "quests" / "the_grotto.json.gz").exists(), "quest data not built")
class GrottoQuestScriptTests(unittest.TestCase):
    def test_every_step_fires_in_order_and_awards_xp(self) -> None:
        runner = make_runner("the_grotto", char_name="Fatecraft")
        assert runner is not None
        sent, xp = _play_through(runner)
        self.assertEqual(runner.done, {b["id"] for b in runner.beats})
        self.assertEqual(xp, 545)
        self.assertGreater(len(sent), 40)
        self.assertIn("complete", runner.status())
        # Inventory delivery belongs to the per-item chest and reward handlers.
        self.assertFalse(any(h.startswith("040002000000") and h[28:32] == "8083"
                             for e in sent for h, _ in e["pieces"]))

    def test_responses_pack_into_valid_packets_for_the_offline_character(self) -> None:
        st = LiveZoneCombatState.create_for_zone(GROTTO_DUNGEON_SLUG, "Fatecraft", class_did=0x7000000B)
        sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=2)
        sess.seq_server = 2
        me = bytes.fromhex("e114080000002a02")
        tr = PendingZoneTransfer(
            handoff_token=b"\x01" * 8, char_iid=me, char_name="Fatecraft", entity_did=0x7002DFBA,
            gender_enum=0x1000, subscription="DDO_OFFLINE_SUB", created_at=time.time(),
        )
        runner = make_runner("the_grotto", char_name="Fatecraft")
        assert runner is not None
        sent, _ = _play_through(runner)
        chat_seqs: list[int] = []
        for entry in sent:
            pkt = build_npc_script_entry_packet(sess, tr, entry, combat_state=st)
            self.assertIsNotNone(pkt)
            assert pkt is not None
            hdr = TurbineHeader.unpack_raw20(pkt[:20])
            assert hdr is not None
            pieces, _chk = split_world_packet(hdr.action, pkt[20:])
            for h, d in pieces:
                self.assertNotIn(bytes.fromhex("2817080000002a02"), h + d)  # live player id swapped out
                self.assertNotIn("Monkfoot".encode("utf-16-le"), d)
                if h[:4] in (b"\x02\x40\x01\x00", b"\x02\x50\x01\x00"):
                    seq = struct.unpack_from("<H", h, 4)[0]
                    if not chat_seqs or chat_seqs[-1] != seq:  # fragments of one message share a number
                        chat_seqs.append(seq)
        # The renumbered chat channel (02 40 + fragmented 02 50) is gap-free, so nothing gets buffered.
        self.assertEqual(chat_seqs, list(range(chat_seqs[0], chat_seqs[0] + len(chat_seqs))))


class KorthosQuestScriptTests(unittest.TestCase):
    QUESTS = {  # quest -> XP the live run awarded
        "heyton_s_rest": 685,
        "the_storehouse_s_secret": 850,
        "the_cannith_crystal": 611,
        "the_collaborator": 3057,
        "stopping_the_sahuagin": 2159,
    }

    def test_each_quest_plays_through_and_packs(self) -> None:
        for slug, xp_live in self.QUESTS.items():
            with self.subTest(quest=slug):
                runner = make_runner(slug, char_name="Fatecraft")
                self.assertIsNotNone(runner)
                assert runner is not None
                sent, xp = _play_through(runner)
                self.assertEqual(runner.done, {b["id"] for b in runner.beats})
                self.assertEqual(xp, xp_live)
                st = LiveZoneCombatState.create_for_zone(slug, "Fatecraft", class_did=0x7000000B)
                sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=2)
                sess.seq_server = 2
                tr = PendingZoneTransfer(
                    handoff_token=b"\x01" * 8, char_iid=bytes.fromhex("e114080000002a02"), char_name="Fatecraft",
                    entity_did=0x7002DFBA, gender_enum=0x1000, subscription="DDO_OFFLINE_SUB",
                    created_at=time.time(), zone_slug=slug,
                )
                for entry in sent:
                    pkt = build_npc_script_entry_packet(sess, tr, entry, combat_state=st)
                    assert pkt is not None
                    hdr = TurbineHeader.unpack_raw20(pkt[:20])
                    assert hdr is not None
                    pieces, _ = split_world_packet(hdr.action, pkt[20:])
                    for h, d in pieces:
                        self.assertNotIn(bytes.fromhex("2817080000002a02"), h + d)
                        self.assertNotIn("Monkfoot".encode("utf-16-le"), d)


class RunnerLogicTests(unittest.TestCase):
    def test_kills_before_objective_unlock_are_awarded_once(self) -> None:
        script = {"beats": [
            {"id": "altar", "kind": "use", "iid": "aa"},
            {"id": "first_group", "kind": "kills", "iids": ["01", "02"], "xp": 10},
            {"id": "second_group", "kind": "kills", "iids": ["03"], "xp": 20},
        ]}
        runner = QuestScriptRunner(script=script)

        self.assertFalse(runner.on_kill("01", 0))
        self.assertFalse(runner.on_kill("03", 1))
        self.assertFalse(runner.poll(2))
        self.assertEqual(runner.on_use("aa", 3).completed, ["altar"])
        self.assertFalse(runner.poll(4))

        completed = runner.on_kill("02", 5)
        self.assertEqual(completed.completed, ["first_group", "second_group"])
        self.assertEqual(completed.xp, 30)
        self.assertFalse(runner.on_kill("02", 6))
        self.assertFalse(runner.poll(7))

    def test_poll_completes_cannith_crystal_early_kill_after_entering_area(self) -> None:
        runner = make_runner("the_cannith_crystal")
        assert runner is not None
        area_index = next(i for i, beat in enumerate(runner.beats)
                          if beat["id"] == "step_7_area")
        area = runner.beats[area_index]
        objective = runner.beats[area_index + 1]
        runner.done.update(beat["id"] for beat in runner.beats[:area_index])
        runner.fired.update(runner.done)

        self.assertFalse(runner.on_kill(objective["iids"][0], 0))
        self.assertFalse(runner.poll(1))
        self.assertEqual(runner.on_position(*area["pos"], 2).completed, [area["id"]])
        self.assertEqual(runner.poll(3).completed, [objective["id"]])
        self.assertNotIn(objective["id"], runner.poll(90).completed)

    def test_unordered_request_beat_waits_for_its_after_beat(self) -> None:
        script = {"beats": [
            {"id": "chest", "kind": "use", "iid": "cc", "response": []},
            {"id": "loot", "kind": "request", "pattern": "0033001284", "after": "chest", "unordered": True,
             "response": [{"delay": 0, "pieces": [["0400", "00"]]}]},
            {"id": "end", "kind": "use", "iid": "ee", "response": []},
        ]}
        r = QuestScriptRunner(script=script)
        body = bytes.fromhex("00330012840800000011223344556677")
        self.assertFalse(r.on_request(body, 0))  # chest not opened yet
        r.on_use("cc", 1)
        r.on_use("ee", 2)  # the main chain moves on; loot stays available
        self.assertNotIn("loot", r.done)
        self.assertEqual(len(r.on_request(body, 3).entries), 1)

    SCRIPT = {
        "live_player_name": "Monkfoot [M]",
        "beats": [
            {"id": "a", "kind": "use", "iid": "aa", "response": [{"delay": 0, "pieces": [["0240", "00"]]}]},
            {"id": "opt", "kind": "use", "iid": "bb", "optional": True, "response": []},
            {"id": "b", "kind": "area", "pos": [0, 0, 0], "radius": 5, "response": [{"delay": 12, "pieces": [["0240", "01"]]}]},
            {"id": "c", "kind": "kills", "iids": ["m1", "m2"], "response": [], "xp": 10},
        ],
    }

    def test_order_optional_delay_kills(self) -> None:
        r = QuestScriptRunner(script=self.SCRIPT)
        self.assertFalse(r.on_position(0, 0, 0, 0.0))  # "b" is not reachable before "a"
        self.assertEqual(len(r.on_use("aa", 0.0).entries), 1)
        self.assertFalse(r.on_use("aa", 1.0))  # fires once
        ev = r.on_position(1, 1, 0, 2.0)  # skips the optional beat
        self.assertIn("opt", r.done)
        self.assertEqual(ev.entries, [])  # its response is delayed 12 s
        self.assertEqual(len(r.poll(14.5).entries), 1)
        self.assertFalse(r.on_kill("m1", 15.0))
        self.assertEqual(r.on_kill("m2", 16.0).xp, 10)

    def test_name_is_swapped_without_changing_length(self) -> None:
        live = "Monkfoot [M]"
        data = (bytes([len(live)]) + live.encode("utf-16-le")).hex()
        script = {"live_player_name": live, "beats": [{"id": "a", "kind": "use", "iid": "aa",
                                                     "response": [{"delay": 0, "pieces": [["0240", data]]}]}]}
        r = QuestScriptRunner(script=script, char_name="Fatecraft")
        out = bytes.fromhex(r.on_use("aa", 0).entries[0]["pieces"][0][1])
        self.assertEqual(len(out), len(bytes.fromhex(data)))
        self.assertIn("Fatecraft".encode("utf-16-le"), out)
        self.assertNotIn("Monkfoot".encode("utf-16-le"), out)


class NewZoneStreamTests(unittest.TestCase):
    NEW_ZONES = ("the_cannith_crystal", "stopping_the_sahuagin", "the_wavecrest_tavern", "the_collaborator", "korthos_island")

    def test_new_zones_stream_in_completely(self) -> None:
        from ddo_offline.ddo_world_flow import build_zone_stage_packets, inspect_zone_stream_state

        for slug in self.NEW_ZONES:
            with self.subTest(zone=slug):
                self.assertTrue((DATA / "zones" / f"{slug}.json.gz").exists())
                sess = TurbineSession(channel="zone", endpoint=("127.0.0.1", 1), session_id=3)
                sess.seq_server = 2
                tr = PendingZoneTransfer(
                    handoff_token=b"\\x02" * 8, char_iid=bytes.fromhex("e114080000002a02"), char_name="Fatecraft",
                    entity_did=0x7002DFBA, gender_enum=0x1000, subscription="DDO_OFFLINE_SUB",
                    created_at=time.time(), zone_slug=slug,
                )
                total, stage, done = 0, 0, False
                first = None
                while not done and stage < 40:
                    pkts, done = build_zone_stage_packets(sess, tr, stage=stage)
                    for pkt in pkts:
                        hdr = TurbineHeader.unpack_raw20(pkt[:20])
                        assert hdr is not None
                        pieces, _ = split_world_packet(hdr.action, pkt[20:])
                        self.assertTrue(pieces)
                        if first is None:
                            first = pieces
                    total += len(pkts)
                    stage += 1
                self.assertTrue(done)
                self.assertGreater(total, 150)
                info = inspect_zone_stream_state(slug)
                self.assertTrue(info["entity_next"])
                self.assertNotEqual((info["x"], info["y"]), (0.0, 0.0))  # a real arrival position


@unittest.skipUnless((DATA / "quests" / "the_grotto.json.gz").exists(), "quest data not built")
class GrottoPlaythroughFixTests(unittest.TestCase):
    def test_quest_npcs_and_objects_are_never_monsters(self) -> None:
        st = LiveZoneCombatState.create_for_zone(GROTTO_DUNGEON_SLUG, "Fatecraft", class_did=0x7000000B)
        for iid in ("e91a1ab004002a03", "934891b104002a03", "0e000001384e1a04", "374b91b104002a03"):
            self.assertIsNone(st._get_or_create_monster(bytes.fromhex(iid)), iid)
        self.assertIsNotNone(st._get_or_create_monster(bytes.fromhex("544991b104002a03")))  # Sahuagin

    def test_secret_door_also_opens_from_the_doorway(self) -> None:
        # Its creation was lost from the live capture, so the client never sees an object to click.
        runner = make_runner("the_grotto", char_name="Fatecraft")
        assert runner is not None
        beat = next(b for b in runner.beats if b["id"] == "secret_door")
        for b in runner.beats:
            if b["id"] == "secret_door":
                break
            runner.done.add(b["id"])
            runner.fired.add(b["id"])
        ev = runner.on_position(*beat["pos"], now=1.0)
        self.assertIn("secret_door", ev.completed)


class BeachBreakableTests(unittest.TestCase):
    def test_beach_barrels_and_crates_break(self) -> None:
        # The spawn database is indexed from an import whose beach objects carry instance byte 0x3f;
        # the stream we send uses 0x57. Weenies now come from the streamed zone itself.
        st = LiveZoneCombatState.create_for_zone("the_grotto", "Fatecraft", class_did=0x7000000B)
        for iid in ("3e000057c0581604", "40000057c0581604", "11000057c0581604"):
            self.assertTrue(st.is_breakable(bytes.fromhex(iid)), iid)
