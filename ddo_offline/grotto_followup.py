"""Captured Grotto ladder objectives and individual chest loot transfers."""

import json
import struct
from functools import lru_cache
from pathlib import Path

CHEST_IID = bytes.fromhex("0d000001384e1a04")
OLD_AMBUSH_IIDS = frozenset(
    prefix + "4991b104002a03"
    for prefix in ("54", "86", "87", "88", "89", "8a", "c9", "ca", "cb", "cc", "cd")
)


@lru_cache(maxsize=1)
def capture() -> dict:
    data_dir = Path(__file__).resolve().parent.parent / "data"
    return json.loads((data_dir / "reference" / "grotto_followup.json").read_text(encoding="utf-8"))


def ladder_beats() -> list[dict]:
    data = capture()
    return [
        {"id": "ladder_gate", "kind": "area", "pos": [-1.18, -9.47, -199.52], "radius": 8.0,
         "response": [{"delay": 0, "pieces": data["ladder_gate"]}]},
        # Horizontal extent of EnvCell 8; the height band selects its raised platform.
        {"id": "upper_ledge", "kind": "area", "pos": [0.0, 30.0, -191.5],
         "bounds": [[-7.5, 22.5, -193.0], [7.5, 37.5, -189.0]],
         "response": [{"delay": 0, "pieces": data["upper_ledge"]}]},
    ]


def ambush_beats(completion: dict) -> tuple[list[dict], list[dict]]:
    """The three groups in the capture spawn after entering and after each preceding group dies."""
    waves = capture()["ambush_waves"]
    beats = [{
        "id": "ambush_enter", "kind": "area", "pos": [2.30, 149.53, -199.48], "radius": 8.0,
        "response": [{"delay": 0, "pieces": spawn["pieces"]} for spawn in waves[0]],
    }]
    for wave_index in range(2):
        beats.append({
            "id": f"ambush_wave_{wave_index + 1}", "kind": "kills",
            "iids": [spawn["iid"] for spawn in waves[wave_index]],
            "response": [{"delay": 9, "pieces": spawn["pieces"]} for spawn in waves[wave_index + 1]],
        })
    beats.append(dict(completion, iids=[spawn["iid"] for spawn in waves[-1]]))
    return beats, [spawn for wave in waves for spawn in wave]


def without_old_ambush(stream: list[dict]) -> list[dict]:
    return [
        dict(entry, pieces=[[h, d] for h, d in entry["pieces"]
                            if h[10:26] not in OLD_AMBUSH_IIDS and h[12:28] not in OLD_AMBUSH_IIDS])
        for entry in stream
    ]


def loot_offer(owner: bytes, taken: set[bytes]) -> list[dict]:
    data = capture()
    return [
        {"kind": "data", "pieces": [[header, body.replace(data["owner_placeholder"], owner.hex())]]}
        for iid, item in data["chest_items"].items() if bytes.fromhex(iid) not in taken
        for header, body in [item["offer"]]
    ]


def take_loot(cs, owner: bytes, iid: bytes, taken: set[bytes]) -> list[bytes]:
    data = capture()
    item = data["chest_items"].get(iid.hex())
    if item is None or iid in taken:
        return []
    slot = cs._alloc_backpack_slot(iid)
    cs.register_item(iid, item["did"], item["name"], slot_id=slot)
    taken.add(iid)
    subs = []
    for header, body in item["take"]:
        h = bytes.fromhex(header)
        d = bytes.fromhex(body.replace(data["owner_placeholder"], owner.hex()))
        if h.startswith(b"\x04\x00\x02") and d.startswith(b"\x00\x07\xc7"):
            d = d[:3] + struct.pack("<I", slot)
        subs.append(h + d)
        if h.startswith(b"\x04\x00\x02"):
            cs.entity_seqs[iid] = struct.unpack_from("<H", h, 4)[0] + 1
    return subs
