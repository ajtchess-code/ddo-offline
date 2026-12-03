"""Dungeon physics replies, room tracking, and the Grotto dungeon vs. starting-beach zones."""

from __future__ import annotations

import gzip
import json
import struct
import unittest

from ddo_offline.ddo_world_flow import (
    DEFAULT_DATA_DIR,
    GROTTO_DUNGEON_SLUG,
    catalog_zone_slug,
    inspect_zone_stream_state,
    parse_physics_75,
    resolve_zone_stream_path,
)
from ddo_offline.world_combat import LiveZoneCombatState, build_physics_ack_75_sub_object


def _real_replies(zone_file: str) -> list[tuple[bytes, bytes]]:
    out = []
    for entry in json.load(gzip.open(DEFAULT_DATA_DIR / "zones" / zone_file, "rt")):
        for hh, dh in entry.get("pieces", []):
            h = bytes.fromhex(hh)
            if h[:3] == b"\x03\x40\x05" and h[5] == 0x75:
                out.append((h, bytes.fromhex(dh)))
    return out


class TestZonePhysics(unittest.TestCase):
    def test_grotto_dungeon_is_separate_from_the_start_beach(self) -> None:
        self.assertEqual(resolve_zone_stream_path("the_grotto").name, "grotto_zone_spawn.json.gz")
        self.assertEqual(resolve_zone_stream_path(GROTTO_DUNGEON_SLUG).as_posix().split("/")[-2:], ["zones", "the_grotto.json.gz"])
        self.assertEqual(catalog_zone_slug(GROTTO_DUNGEON_SLUG), "the_grotto")
        self.assertEqual(catalog_zone_slug("the_grotto"), "shipwreck_shore")

    def test_dungeon_spawn_pose_and_rooms_are_decoded(self) -> None:
        info = inspect_zone_stream_state(GROTTO_DUNGEON_SLUG)
        self.assertEqual(info["pos_flags"] & 0x08, 0x08)
        self.assertIsNotNone(info["room"])
        # Real Grotto coordinates (the old parser produced ~-4e12 / 2e19 here and dropped you into the void)
        self.assertLess(abs(info["x"]), 500)
        self.assertLess(abs(info["z"] + 199), 10)
        self.assertGreater(len({r for r, *_ in info["path_samples"]}), 2)

    def test_replies_match_the_real_server_byte_for_byte(self) -> None:
        for zone_file, slug in (("the_grotto.json.gz", GROTTO_DUNGEON_SLUG), ("korthos_village.json.gz", "korthos_village")):
            info = inspect_zone_stream_state(slug)
            checked = 0
            for h, d in _real_replies(zone_file):
                ph = parse_physics_75(d)
                vx = vy = 0.0
                p = 11 + (2 if ph["pos_flags"] & 0x08 else 0) + 14
                if ph["vel_flags"] & 0x02:
                    vx = struct.unpack_from("<f", d, p)[0]
                    p += 4
                if ph["vel_flags"] & 0x04:
                    vy = struct.unpack_from("<f", d, p)[0]
                built = build_physics_ack_75_sub_object(
                    seq_0340_05=struct.unpack_from("<H", h, 3)[0], client_tick=ph["tick"], cell_id=ph["landblock"],
                    x=ph["x"], y=ph["y"], z=ph["z"], yaw_byte=ph["yaw"], vx=vx, vy=vy,
                    pos_flags=ph["pos_flags"], room=ph["room"], contact=ph["contact"],
                    ground_trailer=info["ground_trailer"], move_trailer=info["move_trailer"],
                )
                # Only the plain standing/running replies this builder makes (no extra speed fields).
                if ph["vel_flags"] & ~0x06 == 0 and ph["trailer"] in (info["ground_trailer"], info["move_trailer"]):
                    self.assertEqual(built, h + d, f"{zone_file}: reply differs from the real server")
                    checked += 1
            self.assertGreater(checked, 5, zone_file)

    def test_room_follows_the_player_through_the_dungeon(self) -> None:
        st = LiveZoneCombatState.create_for_zone(GROTTO_DUNGEON_SLUG, "Hero")
        rooms_seen = set()
        for rm, x, y, z in st.path_samples:
            st.pos_x, st.pos_y, st.pos_z = x + 0.4, y - 0.3, z
            st._update_room_and_floor()
            if rm is not None:
                self.assertEqual(st.room, rm)
                rooms_seen.add(st.room)
        self.assertGreater(len(rooms_seen), 2)


if __name__ == "__main__":
    unittest.main()


class EntityMovement53Tests(unittest.TestCase):
    LIVE_HDR = "0300020000914691b104002a03532a00"
    LIVE_DATA = "0074954d94676f7085410000cff9bec05bd4c00044a93fdf658cc6003a9c3942ce32cf42e74054438100"

    def test_live_npc_move_parses_and_rebuilds_byte_exact(self) -> None:
        import struct

        from ddo_offline.ddo_world_flow import build_entity_move_53, parse_entity_53

        h, d = bytes.fromhex(self.LIVE_HDR), bytes.fromhex(self.LIVE_DATA)
        o = parse_entity_53(d)
        self.assertEqual(o["flags"], 0x74)
        self.assertEqual(o["landblock"], 0xC68C65DF)
        rebuilt = build_entity_move_53(
            struct.unpack_from("<H", h, 3)[0], h[5:13], o["landblock"], o["x"], o["y"], o["z"], o["yaw"],
            pos_flags=o["pos_flags"], vx=o["vx"], vy=o["vy"], vz=o["vz"], game_time=o["time"], pos_seq=o["pos_seq"],
        )
        self.assertEqual(rebuilt, h + d)
