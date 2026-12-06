"""Action scripts: what makes the client animate an attack, a spell or "Using...".

Decoded from the live capture. Every swing the live server:

1. sets `Action@Agent.m_didCurrentAction` (`5a 74`) and `m_didLastAction` (`69 a5`) on the player
   (`04 40 .. 5f 07`), then
2. sends a `04 40 .. 4d` property bundle with the action's script parameters
   (`00 10 <monitor script> <u16 instance> 1b 83 00 <player iid> <count>` + properties):

   | key    | property                                   | example (quarterstaff)      |
   |--------|--------------------------------------------|-----------------------------|
   | 5a 75  | Action@ScriptParams.m_didAction            | 0x70007bbc (attack #3)      |
   | 64 8e  | m_fTargetPitch                             | 0.0                         |
   | 64 83  | m_eChargeScriptID                          | 10 8d ab                    |
   | 6b 37  | m_fAnimationSpeedMultiplier                | 0.592 (attack speed)        |
   | 64 84  | m_eMonitorScriptID                         | 10 9e 39                    |
   | 4b 22  | GCParam_BoolRetVal                         | True                        |
   | 6d d0  | m_fTargetYaw                               | 0.0                         |
   | 5a 23  | CommandScriptParameters::m_nCommandID      | 45                          |
   | 80 53 45 00 10 | m_bTargetIsHardTarget              | False                       |
   | 64 8a  | m_eActionType                              | 2 (attack)                  |
   | 80 63 56 00 10 | m_nSlotID                          | -1                          |
   | 64 8b  | m_eControlScriptID                         | 10 93 e5                    |
   | 64 8c  | position: landblock, pos_flags, [room], xyz, quaternion w x y z |    |
   | 64 81  | (float) 2.0                                |                             |
   | 64 97  | (bool) 1                                   |                             |
   | 64 8d  | target iid (8 B) + `03 9b` + caster (player) iid |                     |
   | 64 98  | secondary action DID                       | 0x700056b7                  |
   | 65 a0  | (float) 10.0                               |                             |
   then `<f64 server time> d0 00 9c 18 8c 53 02 01`.

The attack action is generic ("Attack with the weapon currently in your hand"): the client picks the
animation from the equipped weapon (CL_CombatStyle) and class. Live swings cycle through a chain of
six actions while the player keeps attacking.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Optional

# Live attack chains by CL_CombatStyle (2026-12 capture): quarterstaff and handwraps were observed;
# every other melee style uses the same generic "attack with the weapon in your hand" chain, which
# the client animates for the equipped weapon.
ATTACK_CHAIN_AXE = (0x700056B9, 0x700056CF, 0x700056D3, 0x700056C4)
ATTACK_CHAIN_1HAND = (0x700056CE, 0x700056D2, 0x700056D7, 0x700056DC, 0x700056E4)
ATTACK_CHAIN_STAFF = tuple(range(0x70007BBA, 0x70007BC0))
ATTACK_CHAIN_PUNCH = tuple(range(0x7003B0E8, 0x7003B0EE))
ATTACK_BOW = 0x700056C5
ATTACK_CROSSBOW = 0x700056D5
ATTACK_THROWN = 0x700056DF
ATTACK_SECONDARY = 0x700056B7
COMBAT_STYLE_1HAND = 0x01
COMBAT_STYLE_2H_SWORD = 0x02
COMBAT_STYLE_AXE = 0x03
COMBAT_STYLE_BOW = 0x04
COMBAT_STYLE_CROSSBOW = 0x05
COMBAT_STYLE_DUAL = 0x06
COMBAT_STYLE_KNIFE = 0x07
COMBAT_STYLE_STAFF = 0x09
COMBAT_STYLE_SHIELD = 0x0A
COMBAT_STYLE_THROWN = 0x0B
COMBAT_STYLE_UNARMED = 0x0C
COMBAT_STYLE_REPEATING_CROSSBOW = 0x0F
COMBAT_STYLE_POLEARM = 0x13
COMBAT_STYLE_PUNCH = 0x14
COMBAT_STYLE_DUAL_CROSSBOW = 0x17
COMBO_RESET_SEC = 2.5  # the chain restarts when you stop swinging

PROP_ACTION_CURRENT = bytes.fromhex("5a74")
PROP_ACTION_LAST = bytes.fromhex("69a5")

_HEADER_MID = bytes.fromhex("109e39")  # monitor script id, repeated in the header
_TAIL = bytes.fromhex("d0009c188c530201")


def attack_action_for(combat_style: int, combo_index: int) -> tuple[int, float]:
    """(action DID, animation speed) for the `combo_index`-th consecutive swing or shot."""
    if combat_style == COMBAT_STYLE_BOW:
        return ATTACK_BOW, 1.23
    if combat_style in (COMBAT_STYLE_CROSSBOW, COMBAT_STYLE_REPEATING_CROSSBOW, COMBAT_STYLE_DUAL_CROSSBOW):
        return ATTACK_CROSSBOW, 0.59
    if combat_style == COMBAT_STYLE_THROWN:
        return ATTACK_THROWN, 1.81
    if combat_style in (COMBAT_STYLE_AXE, COMBAT_STYLE_2H_SWORD, COMBAT_STYLE_POLEARM):
        chain = ATTACK_CHAIN_AXE
        return chain[combo_index % len(chain)], 0.59
    if combat_style in (COMBAT_STYLE_1HAND, COMBAT_STYLE_KNIFE, COMBAT_STYLE_DUAL, COMBAT_STYLE_SHIELD):
        chain = ATTACK_CHAIN_1HAND
        return chain[combo_index % len(chain)], 0.59
    chain = ATTACK_CHAIN_PUNCH if combat_style in (COMBAT_STYLE_PUNCH, COMBAT_STYLE_UNARMED) else ATTACK_CHAIN_STAFF
    i = combo_index % len(chain)
    return chain[i], (0.542 if i < 2 else 0.592)


def yaw_byte_to_quaternion(yaw_byte: int) -> tuple[float, float, float, float]:
    """Facing as the (w, x, y, z) rotation about the vertical axis (matches the yaw-byte convention)."""
    heading = math.pi / 2.0 - (yaw_byte & 0xFF) / 256.0 * 2.0 * math.pi
    rot = heading - math.pi / 2.0  # rotation of the model's forward axis (+y) to the heading
    return math.cos(rot / 2.0), 0.0, 0.0, math.sin(rot / 2.0)


def build_action_bundle(
    player_iid: bytes,
    instance: int,
    action_did: int,
    speed: float,
    landblock: int,
    pos_flags: int,
    room: Optional[int],
    xyz: tuple[float, float, float],
    quat: tuple[float, float, float, float],
    target_iid: bytes,
    game_time: float,
    secondary_did: int = ATTACK_SECONDARY,
    header_script: bytes = _HEADER_MID,
    charge_script: bytes = bytes.fromhex("108dab"),
    monitor_script: bytes = _HEADER_MID,
    control_script: bytes = bytes.fromhex("1093e5"),
    tail: bytes = _TAIL,
    command_id: int = 45,
) -> bytes:
    """Body of the `04 40 .. 4d` action-script bundle (see module docstring)."""
    pos = struct.pack("<IB", landblock & 0xFFFFFFFF, pos_flags & 0xFF)
    if pos_flags & 0x08:
        pos += struct.pack("<H", (room or 0) & 0xFFFF)
    pos += struct.pack("<fff", *xyz) + struct.pack("<ffff", *quat)
    props = (
        b"\x5a\x75" + struct.pack("<I", action_did)
        + b"\x64\x8e" + struct.pack("<f", 0.0)
        + b"\x64\x83" + charge_script
        + b"\x6b\x37" + struct.pack("<f", speed)
        + b"\x64\x84" + monitor_script
        + b"\x4b\x22" + b"\x01"
        + b"\x6d\xd0" + struct.pack("<f", 0.0)
        + b"\x5a\x23" + bytes([command_id & 0x7F])
        + bytes.fromhex("8053450010") + b"\x00"
        + b"\x64\x8a" + bytes.fromhex("0002")
        + bytes.fromhex("8063560010") + b"\xe0" + struct.pack("<i", -1)
        + b"\x64\x8b" + control_script
        + b"\x64\x8c" + pos
        + b"\x64\x81" + struct.pack("<f", 2.0)
        + b"\x64\x97" + b"\x01"
        + b"\x64\x8d" + (target_iid[:8] if target_iid else b"\x00" * 8) + b"\x03\x9b" + player_iid[:8]
        + b"\x64\x98" + struct.pack("<I", secondary_did)
        + b"\x65\xa0" + struct.pack("<f", 10.0)
    )
    header = b"\x00" + header_script + struct.pack("<H", instance & 0xFFFF) + b"\x1b\x83\x00" + player_iid[:8] + bytes([19])
    return header + props + struct.pack("<d", game_time) + tail


def parse_action_bundle(data: bytes) -> Optional[dict]:
    """Inverse of `build_action_bundle` for the common (175/177-byte) form; None otherwise."""
    try:
        if data[6:8] != b"\x1b\x83" or data[18:20] != b"\x5a\x75" or data[17] != 19:
            return None
        out: dict = {"instance": struct.unpack_from("<H", data, 4)[0], "player_iid": data[9:17],
                     "header_script": data[1:4]}
        for key, name in ((b"\x64\x83", "charge_script"), (b"\x64\x84", "monitor_script"), (b"\x64\x8b", "control_script")):
            k = data.index(key, 20) + 2
            out[name] = data[k : k + 3]
        out["action_did"] = struct.unpack_from("<I", data, 20)[0]
        out["command_id"] = data[data.index(b"\x5a\x23", 20) + 2]
        out["speed"] = struct.unpack_from("<f", data, data.index(b"\x6b\x37") + 2)[0]
        p = data.index(b"\x64\x8c") + 2
        out["landblock"], out["pos_flags"] = struct.unpack_from("<IB", data, p)
        p += 5
        out["room"] = None
        if out["pos_flags"] & 0x08:
            out["room"] = struct.unpack_from("<H", data, p)[0]
            p += 2
        out["xyz"] = struct.unpack_from("<fff", data, p)
        out["quat"] = struct.unpack_from("<ffff", data, p + 12)
        t = data.index(b"\x64\x8d", p + 28) + 2
        out["target_iid"] = data[t : t + 8]
        out["secondary_did"] = struct.unpack_from("<I", data, data.index(b"\x64\x98", t) + 2)[0]
        g = data.index(b"\x65\xa0", t) + 6
        out["game_time"] = struct.unpack_from("<d", data, g)[0]
        out["tail"] = data[g + 8 :]
        if len(out["tail"]) != len(_TAIL):
            return None
        return out
    except (ValueError, struct.error, IndexError):
        return None


# --------------------------------------------------------------------------- live templates

import gzip as _gzip
import json as _json
from pathlib import Path as _Path

ACTION_TEMPLATES_PATH = _Path(__file__).resolve().parent.parent / "data" / "action_templates.json.gz"


def _is_time_double(b: bytes, i: int) -> bool:
    """Server game time doubles in this era are ~4e7 s: bytes 6..7 look like `8x 41`."""
    return i + 8 <= len(b) and b[i + 7] == 0x41 and (b[i + 6] & 0xF0) == 0x80


def _position_span(b: bytes) -> Optional[tuple[int, int]]:
    """(start, end) of the position value after the `64 8c` key."""
    k = b.find(b"\x64\x8c")
    if k < 0:
        return None
    p = k + 2
    flags = b[p + 4]
    end = p + 5 + (2 if flags & 0x08 else 0) + 12 + 16
    return (p, end) if end <= len(b) else None


def scrub_template(body: bytes, live_player_iid: bytes) -> Optional[bytes]:
    """A live bundle with the recording character's id zeroed and its position cleared."""
    if body[6:8] != b"\x1b\x83":
        return None
    out = bytearray(body.replace(live_player_iid[:8], b"\x00" * 8))
    span = _position_span(bytes(out))
    if span is not None:
        p, end = span
        out[p:end] = bytes(end - p)  # position/rotation: filled in per use
        out[p + 4] = body[p + 4] & ~0x08  # store without the room (added back when the player has one)
        if body[p + 4] & 0x08:
            del out[p + 5 : p + 7]
    return bytes(out)


def _encode_instance(instance: int) -> bytes:
    """Action instances are a compact big-endian counter: `80|hi lo` (always the 2-byte form here)."""
    instance &= 0x7FFF
    return bytes([0x80 | (instance >> 8), instance & 0xFF])


def _last_time_double(b: bytes) -> int:
    for i in range(len(b) - 8, 20, -1):
        if _is_time_double(b, i):
            return i
    return -1


def patch_action_template(
    template: bytes,
    player_iid: bytes,
    instance: int,
    landblock: int,
    pos_flags: int,
    room: Optional[int],
    xyz: tuple[float, float, float],
    quat: tuple[float, float, float, float],
    target_iid: Optional[bytes],
    game_time: float,
) -> bytes:
    """Fill a scrubbed live template in for the offline character (see `scrub_template`)."""
    b = bytearray(template)
    b[4:6] = _encode_instance(instance)
    b[9:17] = player_iid[:8]
    j = bytes(b).find(b"\x03\x9b" + b"\x00" * 8)  # the action's owner
    if j >= 0:
        b[j + 2 : j + 10] = player_iid[:8]
    k = bytes(b).find(b"\x64\x8c")
    if k >= 0:
        p = k + 2
        old_end = p + 5 + 12 + 16
        flags = (pos_flags & 0xFF) | (b[p + 4] & ~0x08 & 0xFF)
        if room is None:
            flags &= ~0x08
        pos = struct.pack("<IB", landblock & 0xFFFFFFFF, flags)
        if flags & 0x08:
            pos += struct.pack("<H", (room or 0) & 0xFFFF)
        pos += struct.pack("<fff", *xyz) + struct.pack("<ffff", *quat)
        b[p:old_end] = pos
    t = bytes(b).find(b"\x64\x8d")
    if t >= 0 and target_iid and len(target_iid) >= 8:
        b[t + 2 : t + 10] = target_iid[:8]
    i = _last_time_double(bytes(b))
    if i >= 0:
        struct.pack_into("<d", b, i, game_time)
    return bytes(b)


def bundle_script_header(bundle: bytes) -> tuple[bytes, bytes]:
    """(script bytes, instance bytes) of a bundle: `00 <3B script> <80|hi lo instance> 1b 83 ...`."""
    return bundle[1:4], bundle[4:6]


def build_action_end(script: bytes, instance: bytes, game_time: float) -> bytes:
    """Body of the `04 40 .. 4e` that ends an action script instance."""
    return b"\x00" + script + instance + struct.pack("<d", game_time)


@dataclass
class ActionTemplate:
    bundles: list[bytes]
    followup: Optional[bytes] = None


class ActionLibrary:
    """Live action templates + which action the live server ran for each client request."""

    def __init__(self, path: _Path = ACTION_TEMPLATES_PATH) -> None:
        self.templates: dict[int, ActionTemplate] = {}
        self.run_as: dict[int, list[int]] = {}
        try:
            with _gzip.open(path, "rt", encoding="utf-8") as fh:
                data = _json.load(fh)
        except (OSError, ValueError):
            return
        for k, v in data.get("templates", {}).items():
            self.templates[int(k, 16)] = ActionTemplate(
                bundles=[bytes.fromhex(x) for x in v.get("bundles", [])],
                followup=bytes.fromhex(v["followup"]) if v.get("followup") else None,
            )
        self.run_as = {int(k, 16): [int(x, 16) for x in v] for k, v in data.get("run_as", {}).items()}

    def resolve(self, requested: int, combat_style: int, combo_index: int) -> Optional[int]:
        """The action to run for a client request (attacks follow the weapon's combo chain)."""
        if requested == ATTACK_SECONDARY:
            act, _speed = attack_action_for(combat_style, combo_index)
            if act in self.templates:
                return act
            # no recording of this weapon style yet: the staff chain still swings the weapon in hand
            act, _speed = attack_action_for(COMBAT_STYLE_STAFF, combo_index)
            return act if act in self.templates else None
        if requested in self.templates:
            return requested
        for act in self.run_as.get(requested, []):
            if act in self.templates:
                return act
        derived = derive_progress_template(requested, self.templates)
        if derived is not None:
            self.templates[requested] = derived
            return requested
        return None


# Progress-bar actions ("Resting...", "Using...", "Reading...") share one bundle layout: the action DID
# and its charge-up / delivery / hold scripts. Recorded model: Rest (0x7000257B).
PROGRESS_MODEL_ACTION = 0x7000257B
_PROGRESS_SCRIPT_PROPS = (
    "Action@Action.m_eChargeUpScriptID",
    "Action@Action.m_eDeliveryScriptID",
    "Action@Action.m_eHoldScriptID",
)


def _packed_script(script_id: int) -> bytes:
    """Script ids (0x1000xxxx) are written as their low 15 bits with the high bit set, big endian."""
    return struct.pack(">H", 0x8000 | (script_id & 0x7FFF))


def derive_progress_template(action: int, templates: dict) -> Optional["ActionTemplate"]:
    """Build an unrecorded progress-bar action from the recorded Rest action, using the game data.

    Needs the client's templates (the player's DDO folder): the action must use the same progress
    bar and target type as Rest, and name the three scripts that the Rest bundle carries.
    """
    model = templates.get(PROGRESS_MODEL_ACTION)
    if model is None or action >> 24 != 0x70:
        return None
    try:
        from .templates import template_properties

        props = template_properties(action) or {}
        ref = template_properties(PROGRESS_MODEL_ACTION) or {}
    except Exception:
        return None
    if not props or not ref or props.get("Progress@Action.m_eBar") != ref.get("Progress@Action.m_eBar"):
        return None
    pairs = []
    for key in _PROGRESS_SCRIPT_PROPS:
        old, new = ref.get(key), props.get(key)
        if not isinstance(old, int) or not isinstance(new, int):
            return None
        pairs.append((_packed_script(old), _packed_script(new)))
    old_hold, new_hold = ref.get("Action@Action.m_fHoldDuration"), props.get("Action@Action.m_fHoldDuration")
    bundles = []
    for b in model.bundles:
        b = b.replace(struct.pack("<I", PROGRESS_MODEL_ACTION), struct.pack("<I", action))
        if isinstance(old_hold, (int, float)) and isinstance(new_hold, (int, float)):
            # `64 82 <f32>`: the hold (progress bar) duration
            b = b.replace(b"\x64\x82" + struct.pack("<f", old_hold), b"\x64\x82" + struct.pack("<f", new_hold))
        for old, new in pairs:
            b = b.replace(b"\x10" + old, b"\x10" + new)
        bundles.append(b)
    return ActionTemplate(bundles=bundles, followup=None)


def action_hold_seconds(action: int, default: float = 0.0) -> float:
    try:
        from .templates import template_properties

        v = (template_properties(action) or {}).get("Action@Action.m_fHoldDuration")
        return float(v) if v else default
    except Exception:
        return default


_LIBRARY: Optional[ActionLibrary] = None


def action_library() -> ActionLibrary:
    global _LIBRARY
    if _LIBRARY is None:
        _LIBRARY = ActionLibrary()
    return _LIBRARY


@dataclass
class ActionPlayer:
    """Runs action scripts for the offline character the way the live server did.

    Per action: end the previous action's main script (`4e`), clear then set
    `m_didCurrentAction` / `m_didLastAction` (`5f`), then send the recorded bundles (`4d`).
    `followup()` sends the recorded hit/result bundle a moment later.
    """

    library: ActionLibrary = field(default_factory=action_library)
    next_instance: int = 0x0200
    current: Optional[tuple[bytes, bytes]] = None  # (script, instance) of the running main bundle
    current_action: int = 0
    combo_index: int = 0
    last_swing: float = 0.0

    def _instance(self) -> int:
        v = self.next_instance
        self.next_instance = 0x0200 if v >= 0x7FF0 else v + 2
        return v

    def next_attack(self, combat_style: int, now: float) -> Optional[int]:
        if now - self.last_swing > COMBO_RESET_SEC:
            self.combo_index = 0
        act = self.library.resolve(ATTACK_SECONDARY, combat_style, self.combo_index)
        self.combo_index += 1
        self.last_swing = now
        return act

    def start(self, action: int, player_iid: bytes, where: dict, target_iid: Optional[bytes], game_time: float) -> list[tuple[str, bytes]]:
        """[(kind, body)] with kind '4e' (end), '5f' (property data) or '4d' (bundle)."""
        tmpl = self.library.templates.get(action)
        if tmpl is None:
            return []
        out: list[tuple[str, bytes]] = []
        if self.current is not None:
            out.append(("4e", build_action_end(self.current[0], self.current[1], game_time)))
            out.append(("5f", b"\x00" + PROP_ACTION_CURRENT + b"\x00\x00\x00\x00"))
        did = struct.pack("<I", action)
        out.append(("5f", b"\x00" + PROP_ACTION_CURRENT + did))
        out.append(("5f", b"\x00" + PROP_ACTION_LAST + did))
        for bundle in tmpl.bundles:
            body = self._fill(bundle, player_iid, where, target_iid, game_time)
            out.append(("4d", body))
            self.current = bundle_script_header(body)
        self.current_action = action
        return out

    def followup(self, player_iid: bytes, where: dict, target_iid: Optional[bytes], game_time: float) -> list[tuple[str, bytes]]:
        tmpl = self.library.templates.get(self.current_action)
        if tmpl is None or tmpl.followup is None:
            return []
        return [("4d", self._fill(tmpl.followup, player_iid, where, target_iid, game_time))]

    def _fill(self, bundle: bytes, player_iid: bytes, where: dict, target_iid: Optional[bytes], game_time: float) -> bytes:
        return patch_action_template(
            bundle,
            player_iid,
            self._instance(),
            where["landblock"],
            where.get("pos_flags", 0),
            where.get("room"),
            where["xyz"],
            yaw_byte_to_quaternion(where.get("yaw", 0)),
            target_iid,
            game_time,
        )


def client_action_requests(sub_body: bytes) -> list[int]:
    """Distinct non-attack, non-equip action DIDs in a client frame (`5a 75 <did>`; equips carry `5f c1`)."""
    out: list[int] = []
    i = sub_body.find(b"\x5a\x75")
    while i >= 0:
        if i + 6 <= len(sub_body) and sub_body[i + 5] == 0x70:
            did = struct.unpack_from("<I", sub_body, i + 2)[0]
            if sub_body[i + 6 : i + 8] != b"\x5f\xc1" and did != ATTACK_SECONDARY and did not in out:
                out.append(did)
        i = sub_body.find(b"\x5a\x75", i + 2)
    return out
