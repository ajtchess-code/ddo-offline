"""Turn raw DDO packet captures into readable, shareable, privacy-scrubbed records.

Input: a Wireshark/pktmon `.pcap`/`.pcapng` of the live game, or a `captures/ddo_udp_*.jsonl` log
from the offline server. Output: one JSON record per datagram with the packet *decompressed*
(using the Huffman codebooks in the player's own `client_general.dat`), split into the same
`[header_hex, data_hex]` sub-object pieces used by `data/zones/*.json.gz`, plus annotations:

- `physics`: decoded server physics replies (position, dungeon room, velocity flags)
- `move`: decoded client movement frames (tick, per-tick input slots incl. unknown action slots)
- `texts`: readable UTF-16 / ASCII strings (chat, names)
- `strings`: localized string tokens resolved against the player's `localized_strings` table
  (quest names, dialogue lines, objectives, score cards), when the database is available
- `ui`: UI message channel (`02 40` / `02 50`) message type, e.g. dialogue / objective / banner
- `quest_state`: quest IDs and state words from the server's quest update RPC
- `quest_rewards`: reward container IDs from offers and submissions
- `entity_moves`: NPC/monster movement (`03 00 02 <seq> <iid> 53`): position, room, velocity, yaw
- `spawn`: entity creation (`04 00 <iid> .. 80 83`) with its DID
- `marker`: notes typed during recording (or `!mark` in game)

Nothing here needs the DDO install once decoded, so the records can be reviewed by anyone.
"""

from __future__ import annotations

import gzip
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .client_rpc import parse_rpc
from .ddo_world_flow import _read_varint16_be, packet_flag_names, parse_entity_53, parse_physics_75, split_world_packet
from .huffman import DDO_WORLD_C2S_GUID, DDO_WORLD_S2C_GUID, TurbineHuffmanDecoder
from .pcap_analyzer import iter_pcap_udp
from .turbine_protocol import TurbineHeader

CHAT_PORTS = range(2900, 2911)
GAME_PORTS = range(9000, 9101)


def is_turbine_port(port: int) -> bool:
    return port in CHAT_PORTS or port in GAME_PORTS


# --------------------------------------------------------------------------- privacy

_SESSION_INFO_STR = re.compile(rb"\x01([\x03-\x40])((?:[\x20-\x7e]\x00){3,64})")
_IPV4_ASCII = re.compile(rb"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
# Bearer/session tokens the live server hands the client (e.g. the `f0 00` subtype 0x16 store/SSO
# token is a JWT: base64url `eyJ...`). Same-length X runs keep packet lengths intact.
_JWT_ASCII = re.compile(rb"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]{4,}){1,2}")
_JWT_U16 = re.compile(rb"e\x00y\x00J\x00(?:[A-Za-z0-9_.\-]\x00){12,}")
_IPV4_U16 = re.compile(rb"(?<![0-9.]\x00)(?:[0-9]\x00){1,3}(?:\.\x00(?:[0-9]\x00){1,3}){3}(?![0-9.]\x00)")


@dataclass
class Scrubber:
    """Replaces personal strings (account, subscription, login tickets, Windows user name) with
    same-length `X` runs in every byte payload, in both ASCII and UTF-16LE form, so packet
    lengths and checksums of everything else stay intact."""

    secrets: set[str] = field(default_factory=set)

    def add(self, *values: Optional[str]) -> None:
        for v in values:
            v = (v or "").strip()
            if len(v) >= 3:
                self.secrets.add(v)

    def learn_from_connect_request(self, payload: bytes) -> None:
        """Pick up the subscription name and GLS ticket from a plaintext ConnectRequest."""
        from .udp_server import parse_connect_request_payload

        info = parse_connect_request_payload(payload[22:]) if len(payload) > 22 else None
        if info is not None:
            self.add(info.subscription, info.gls_ticket)

    def learn_from_session_info(self, framed: bytes) -> None:
        """Learn every string in the server's `06 81 0e` session-info messages.

        Seen in live captures: account name (key 0x06f3), the player's public IP (0x0919) and the
        world name (0x07f9), each as `<u16 key> 01 <u8 len> <UTF-16 text>`.
        """
        i = framed.find(b"\x06\x81\x0e")
        while i >= 0:
            m = _SESSION_INFO_STR.search(framed, i + 3, i + 3 + 160)
            if m:
                self.add(m.group(2).decode("utf-16-le", "ignore"))
            i = framed.find(b"\x06\x81\x0e", i + 3)

    def scrub(self, data: bytes) -> bytes:
        for s in sorted(self.secrets, key=len, reverse=True):
            u8 = s.encode("utf-8", "ignore")
            u16 = s.encode("utf-16-le", "ignore")
            if u8 and u8 in data:
                data = data.replace(u8, b"X" * len(u8))
            if u16 and u16 in data:
                data = data.replace(u16, b"X\x00" * (len(u16) // 2))
        # Any IPv4 address (the player's public IP is sent at login), ASCII or UTF-16.
        data = _IPV4_ASCII.sub(lambda m: b"X" * len(m.group()), data)
        data = _IPV4_U16.sub(lambda m: b"X\x00" * (len(m.group()) // 2), data)
        data = _JWT_ASCII.sub(lambda m: b"X" * len(m.group()), data)
        data = _JWT_U16.sub(lambda m: b"X\x00" * (len(m.group()) // 2), data)
        return data

    def scrub_text(self, text: str) -> str:
        for s in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(s, "X" * len(s))
        text = re.sub(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]{4,}){1,2}", lambda m: "X" * len(m.group()), text)
        return re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])", lambda m: "X" * len(m.group()), text)


# --------------------------------------------------------------------------- annotations

_U16_RE = re.compile(rb"(?:[\x20-\x7e]\x00){4,}")
_ASCII_RE = re.compile(rb"[\x20-\x7e]{6,}")


def readable_strings(data: bytes, limit: int = 8) -> list[str]:
    out: list[str] = []
    for m in _U16_RE.finditer(data):
        out.append(m.group().decode("utf-16-le", "ignore"))
        if len(out) >= limit:
            return out
    for m in _ASCII_RE.finditer(data):
        s = m.group().decode("ascii", "ignore")
        if not all(c in "0123456789abcdefABCDEF" for c in s):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def decode_move_frame(d27: bytes) -> Optional[dict[str, Any]]:
    """Client `03 40 02 <seq> 27 <len>` movement frame body (see world_combat.handle_movement_packet).

    Slots are a 4-tick ring buffer (oldest -> newest). `act` and `extra` are bytes whose meaning
    isn't decoded yet (jump / crouch / action state are expected there), kept for analysis.
    """
    if len(d27) < 46:
        return None
    return {
        "tick": struct.unpack_from("<I", d27, 18)[0],
        "move": d27[22:26].hex(),
        "act": d27[26:30].hex(),
        "yaw": d27[30:34].hex(),
        "yaw2": d27[34:38].hex(),
        "pitch": d27[38:42].hex(),
        "extra": d27[42:].hex(),
    }


# UI message types seen on the `02 40` (and fragmented `02 50`) channel. Body layout:
# `00 <u16 type> <u16 packed id> <u32 length> ...`, with string tokens inline.
# Identified from the Grotto + Korthos live capture by the strings each type carries.
UI_MESSAGE_TYPES: dict[int, str] = {
    0x02: "action_result",    # timed-action outcome text: "Success", "Rested.", "Dead"
    0x04: "panel",            # adventure score card / area summary panel (XP breakdown, bonuses)
    0x06: "dialogue",         # NPC conversation window: NPC text + reply options, ends with NPC iid
    0x08: "hail",             # player + NPC names when a conversation/hail starts
    0x09: "banner",           # centre-screen banner: Quest Advanced / New Objective / Adventure Completed
    0x0a: "dialogue_close",   # 9 bytes, same class (73 85) as dialogue
    0x0b: "death_notice",     # "Death has claimed another! <name> was slain by <monster> at level <n>"
    0x0d: "description",      # reply to the client's 0x0b description request (both class 26 8b)
    0x0e: "socket_info",      # augment socket / crest names ("Bat Socket", "Crest of the Snake")
    0x1b: "system_text",      # combat log + system chat (attack rolls, damage, XP gained, NPC barks)
    0x1e: "examine",          # item examine text (reply to the client's 0x1d examine request)
    0x21: "companion_bar",    # hireling/companion command tooltips
    0x23: "item_info",        # item name + description for inventory items
    0x3e: "quest_list",       # quests available here (DungeonMaster, quest names)
    0x41: "objectives",       # quest journal objective list (incl. optional / Inferno objectives)
    0x42: "area_info",        # area / quest description, zone name on entry
    0x44: "xp_popup",         # floating "+ XP"
    0x46: "npc_speech",       # NPC overhead speech ("Follow me.", "Go up the ladder...")
    0xb4: "social_names",     # server-wide who/social feed with character names (not used offline)
    0xbb: "social_guilds",    # server-wide who/social feed with names and guild names (not used offline)
    0xc8: "social_feed",      # server-wide who/social feed (~7,000 per session; not used offline)
}

# Exact `(interface, method)` UI/RPC message classifications (avoids method-ID collisions across interfaces).
UI_RPC_TYPES: dict[tuple[int, int], str] = {
    (0x83A1, 0x07): "banner_did",
    (0x83A1, 0x09): "banner",
    (0x83A5, 0x1B): "system_text",
    (0x83A5, 0x42): "area_info",
    (0x83A5, 0x46): "npc_speech",
    (0x83AB, 0x8B): "controller_update",
    (0x83B5, 0x3E): "quest_list",
    (0x83B5, 0x41): "objectives",
    (0x83B5, 0x42): "quest_summary",
    (0x83B5, 0x4A): "set_quest_flags",
    (0x83B5, 0x4B): "clear_quest_flags",
    (0x83B5, 0x4C): "clear_target_prop",
    (0x83B5, 0x5E): "clear_target_decay",
    (0x83B5, 0x62): "clear_target_reward",
    (0x83B5, 0x73): "quest_state",
    (0x83B5, 0x8D): "clear_target_trap_feat",
    (0x84FA, 0x3F): "effect_remove",
    (0x84FA, 0x41): "effect_add",
    (0x8518, 0x10): "combat_update",
    (0x8573, 0x06): "dialogue",
    (0x8573, 0x0A): "dialogue_close",
    (0x86AA, 0x0C): "area_update",
    (0x8A38, 0x1E): "examine",
    (0x8B26, 0x0D): "description",
}

# Client requests on `02 40 .. 80 bd` (body `00 <u16 type> <u16 class> ...`), see docs/PROTOCOL_MESSAGES.md.
CLIENT_REQUEST_TYPES: dict[int, str] = {
    0x01: "hover",            # 0x8653/0x01 cursor hover
    0x03: "target",
    0x04: "quest_panel",
    0x05: "tooltip",
    0x09: "use_timed_object",
    0x0B: "description_request",
    0x10: "quest_entrance",
    0x11: "move_item",
    0x1d: "examine_request",
    0x21: "equip_or_use",
    0x33: "take_item",
    0x39: "select_item",
}

CLIENT_RPC_REQUEST_TYPES: dict[tuple[int, int], str] = {
    (0x8573, 0x01): "dialogue_click",
    (0x895A, 0x01): "bank_query_items",
    (0x895A, 0x0B): "bank_deposit",
    (0x895A, 0x0C): "bank_withdraw",
    (0x895A, 0x3C): "bank_request_tabs",
    (0x895A, 0x67): "bank_query_page",
    (0x879E, 0x01): "set_item_locked",
    (0x8412, 0x41): "sort_inventory",
    (0x8AE1, 0x0B): "activate_ability",
}

# Per-object operations (`04 00 <channel> <seq> <iid> <op>`, `04 40` for the player's own object, and
# `02 40` for the player's private properties). Identified with the game's property schema.
OBJECT_OPS: dict[str, str] = {
    "8083": "create",                 # object creation (fragmented with `04 10` when large)
    "5f": "set_property",             # 00 <prop id> <value>
    "61": "clear_property",           # 00 <u32 prop id>: AI target cleared, Enraged/Helpless ended...
    "6c": "remove",                   # `04 04` form; bursts on zone exit, objects leaving range
    "4d": "script_start",             # 00 <3-byte script> <instance> ... (action/effect bundle)
    "7a": "script_progress",          # 00 <3-byte script> <instance> <f32 0..1>
    "4e": "script_end",               # 00 <3-byte script> <instance> <f64 time>
    "80ab": "listener_bitfields",     # 00 <u32 count> (<u32 sys> <u32 sub> <bits> <f64 server time>)...
    "80bd": "ui_message",
}
PLAYER_CHANNEL_OPS: dict[str, str] = {
    "5e": "set_private_property",     # e.g. Conversation_TalkingToNPC, Ki_RegenRate, Combat_AttackBonus
    "60": "clear_private_property",   # 00 <u32 prop id>
    "80bd": "ui_message",
}


def load_string_tokens(db_path: Optional[Path], min_len: int = 2) -> dict[tuple[int, int], str]:
    """(table_did, token_id) -> text from the player's `localized_strings` table (empty if unavailable)."""
    tokens: dict[tuple[int, int], str] = {}
    if not db_path or not Path(db_path).exists():
        return tokens
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for tbl, tok, txt in conn.execute("SELECT table_did, token_id, text FROM localized_strings"):
                if txt and len(str(txt).strip()) >= min_len:
                    tokens[(int(tbl), int(tok))] = str(txt).strip()
        finally:
            conn.close()
    except Exception:
        return {}
    return tokens


def resolve_string_tokens(data: bytes, tokens: dict[tuple[int, int], str], limit: int = 6) -> list[str]:
    """Find string references in `data`. On the wire a string is `<u32 token_id><u32 table_did>`
    (table DIDs are 0x25xxxxxx); token ids are only unique within their table, so both must match."""
    out: list[str] = []
    if not tokens:
        return out
    for i in range(0, max(0, len(data) - 7)):
        if data[i + 7] != 0x25:
            continue
        tok, tbl = struct.unpack_from("<II", data, i)
        txt = tokens.get((tbl, tok))
        if txt is not None and txt not in out:
            out.append(txt)
            if len(out) >= limit:
                break
    return out


class EntityNamer:
    """Resolve an entity DID to its display name via the player's `client_gamelogic.dat`
    (weenie `0x79xxxxxx` record -> first string reference) and the `localized_strings` tokens."""

    def __init__(self, ddo_install_dir: Optional[Path], tokens: dict[tuple[int, int], str]) -> None:
        self.tokens = tokens
        self.cache: dict[int, str] = {}
        self.arch = None
        gl = Path(ddo_install_dir) / "client_gamelogic.dat" if ddo_install_dir else None
        if gl is not None and gl.exists() and tokens:
            try:
                from .dat_reader import TurbineDatArchive

                self.arch = TurbineDatArchive(gl)
                self.arch.__enter__()
            except Exception:
                self.arch = None

    def __call__(self, did: int) -> str:
        if self.arch is None:
            return ""
        from .zone_importer import _resolve_did_name

        try:
            return _resolve_did_name(did, self.arch, self.tokens, self.cache)
        except Exception:
            self.cache[did] = ""
            return ""

    def close(self) -> None:
        if self.arch is not None:
            try:
                self.arch.__exit__(None, None, None)
            except Exception:
                pass
            self.arch = None


def decode_ui_message(header: bytes, data: bytes) -> Optional[dict[str, Any]]:
    """Classify a `02 40` / `02 50` UI message (first fragment only for `02 50`)."""
    if header[:2] not in (b"\x02\x40", b"\x02\x50") or len(data) < 9 or data[0] != 0:
        return None
    mtype, iface = struct.unpack_from("<HH", data, 1)
    if not (iface & 0x8000):
        return None
    kind = UI_RPC_TYPES.get((iface, mtype))
    if kind is None:
        if mtype == 0x06 or mtype not in UI_MESSAGE_TYPES:
            return None
        kind = UI_MESSAGE_TYPES[mtype]
    length = struct.unpack_from("<I", data, 5)[0]
    out: dict[str, Any] = {"type": mtype, "kind": kind, "length": length}
    if (iface, mtype) == (0x8573, 0x06):
        end = 9 + length
        if length >= 8 and end <= len(data):
            out["npc_iid"] = data[end - 8 : end].hex()
    elif (iface, mtype) == (0x84FA, 0x41) and 9 + length <= len(data):
        from .effect_bar import parse_add_effect_payload

        eff = parse_add_effect_payload(data[9 : 9 + length])
        if eff is not None:
            out["effect_did"] = f"0x{int(eff['effect_did']):08x}"
            if "effect_id" in eff:
                out["effect_id"] = eff["effect_id"]
            if "duration" in eff:
                out["duration"] = eff["duration"]
    elif (iface, mtype) == (0x84FA, 0x3F) and 9 + length <= len(data):
        from .effect_bar import parse_remove_effect_payload

        eid = parse_remove_effect_payload(data[9 : 9 + length])
        if eid is not None:
            out["effect_id"] = eid
    if (
        mtype == 0x41
        and data[:9] == bytes.fromhex("004100b583d1010000")
        and len(data) == 436
        and data[97:105] == bytes.fromhex("51ef64012e1a0025")
        and data[143:151] == bytes.fromhex("b120bf0d2e1a0025")
    ):
        # The Cannith Crystal's recorded Korthos Hall objective layout.
        out["cultists_remaining"] = struct.unpack_from("<I", data, 135)[0]
    return out


def annotate(
    pieces: list[tuple[bytes, bytes]],
    direction: str,
    tokens: Optional[dict[tuple[int, int], str]] = None,
    namer: Optional[Any] = None,
) -> dict[str, Any]:
    notes: dict[str, Any] = {}
    texts: list[str] = []
    strings: list[str] = []
    for h, d in pieces:
        if h[:2] == b"\x02\x40" and h[6:8] == b"\x80\xbd":
            call = parse_rpc(d)
            if call and call.interface == 0x86F6:
                reward = None
                if direction == "S->C" and call.method == 0x01 and len(call.payload) == 12:
                    reward = {"kind": "offer", "container_iid": call.payload[4:].hex()}
                if direction == "C->S" and call.method == 0x05 and len(call.payload) == 8:
                    reward = {"kind": "submit", "container_iid": call.payload.hex()}
                if reward is not None:
                    notes.setdefault("quest_rewards", []).append(reward)
            if (direction == "S->C" and call and (call.interface, call.method) == (0x83B5, 0x73)
                    and len(call.payload) == 20):
                state_a, state_b, quest_did, state_c, npc_did = struct.unpack("<5I", call.payload)
                notes.setdefault("quest_state", []).append({
                    "quest_did": f"0x{quest_did:08x}",
                    "npc_did": f"0x{npc_did:08x}",
                    "state_words": [state_a, state_b, state_c],
                })
        if direction == "S->C" and h[:3] == b"\x03\x00\x02" and len(h) >= 14 and h[13] == 0x53:
            mv = parse_entity_53(d)
            if mv is not None:
                mv = {k: v for k, v in mv.items() if k != "time"}
                mv["iid"] = h[5:13].hex()
                notes.setdefault("entity_moves", []).append(mv)
        if direction == "S->C":
            ui = decode_ui_message(h, d)
            if ui is not None:
                notes.setdefault("ui", []).append(ui)
            if h[:2] == b"\x04\x00" and len(h) >= 16 and h[14:16] == b"\x80\x83" and len(d) >= 13:
                did = struct.unpack_from("<I", d, 9)[0]
                spawn: dict[str, Any] = {"iid": h[6:14].hex(), "did": "0x%08x" % did}
                if namer is not None:
                    name = namer(did)
                    if name:
                        spawn["name"] = name
                notes.setdefault("spawn", []).append(spawn)
        if tokens:
            for txt in resolve_string_tokens(d, tokens):
                if txt not in strings:
                    strings.append(txt)
        if direction == "S->C" and h[:3] == b"\x03\x40\x05" and len(h) >= 6 and h[5] == 0x75:
            ph = parse_physics_75(d)
            if ph is not None:
                ph = dict(ph)
                ph["trailer"] = bytes(ph["trailer"]).hex()  # type: ignore[arg-type]
                ph["pos_extra"] = bytes(ph["pos_extra"]).hex()  # type: ignore[arg-type]
                notes.setdefault("physics", []).append(ph)
        if direction == "C->S" and h[:2] == b"\x02\x40" and h[6:8] == b"\x80\xbd" and len(d) >= 5:
            call = parse_rpc(d)
            if call is not None and (call.interface, call.method) != (0x8653, 0x01):
                kind = CLIENT_RPC_REQUEST_TYPES.get((call.interface, call.method))
                if kind is None and call.method != 0x01:
                    kind = CLIENT_REQUEST_TYPES.get(call.method)
                if kind is not None:
                    notes.setdefault("requests", []).append({
                        "type": call.method,
                        "interface": f"0x{call.interface:04x}",
                        "kind": kind,
                    })
        if direction == "C->S" and h[:3] == b"\x03\x40\x02" and len(h) >= 6 and h[5] == 0x27:
            mv = decode_move_frame(d)
            if mv is not None:
                notes.setdefault("move", []).append(mv)
        texts.extend(readable_strings(d, limit=4))
    if texts:
        notes["texts"] = texts[:8]
    if strings:
        notes["strings"] = strings[:12]
    return notes


# --------------------------------------------------------------------------- decoding


@dataclass
class _Flow:
    server_port: int
    channel: str
    packets: int = 0


@dataclass
class DecodeStats:
    datagrams: int = 0
    decoded: int = 0
    undecoded: int = 0
    by_framing: dict[str, int] = field(default_factory=dict)
    zones: dict[int, int] = field(default_factory=dict)  # server port -> packets
    markers: list[dict[str, Any]] = field(default_factory=list)
    split_errors: int = 0  # decoded packets whose body could not be split into sub-objects


def load_codebooks(ddo_install_dir: Optional[Path]) -> tuple[Optional[TurbineHuffmanDecoder], Optional[TurbineHuffmanDecoder]]:
    if not ddo_install_dir:
        return None, None
    gen = Path(ddo_install_dir) / "client_general.dat"
    if not gen.exists():
        return None, None
    return (
        TurbineHuffmanDecoder.from_client_general_dat(gen, guid=DDO_WORLD_C2S_GUID),
        TurbineHuffmanDecoder.from_client_general_dat(gen, guid=DDO_WORLD_S2C_GUID),
    )


def _unframe(raw: bytes, dec: Optional[TurbineHuffmanDecoder]) -> tuple[Optional[bytes], str]:
    """Return a raw20 packet (20-byte header + body) and how it was framed on the wire."""
    if len(raw) >= 20:
        rh = TurbineHeader.unpack_raw20(raw[:20])
        if rh is not None and rh.data_length == len(raw) - 20:
            return raw, "raw20"
    un = TurbineHeader.unpack_session_uncompressed(raw)
    if un is not None:
        return raw[0:2] + raw[3:], "sid+00"
    if dec is not None:
        de = dec.decompress(raw)
        if de and len(de) >= 20:
            dh = TurbineHeader.unpack_raw20(de[:20])
            if dh is not None and dh.data_length == len(de) - 20:
                return de, "huffman"
    return None, "undecoded"


def iter_capture(path: Path) -> Iterator[tuple[int, float, str, int, str, int, bytes, Optional[str]]]:
    """(index, time, src_ip, src_port, dst_ip, dst_port, payload, marker) from pcap(ng) or jsonl."""
    if path.suffix.lower() == ".jsonl":
        t0: Optional[float] = None
        for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            row = json.loads(line)
            ts = row.get("timestamp") or ""
            try:
                from datetime import datetime

                tval = datetime.fromisoformat(ts).timestamp()
            except Exception:
                tval = idx * 0.01
            t0 = tval if t0 is None else t0
            if row.get("marker"):
                yield idx, tval - t0, "", 0, "", 0, b"", str(row["marker"])
                continue
            raw = bytes.fromhex(row.get("raw_hex") or "")
            ch = row.get("channel", "world")
            srv = {"world": 9000, "zone": 9001, "chat": 2900}.get(ch, 9000)
            rport = int(row.get("remote_port") or 50000)
            if row.get("direction") == "S->C":
                yield idx, tval - t0, "server", srv, "client", rport, raw, None
            else:
                yield idx, tval - t0, "client", rport, "server", srv, raw, None
        return
    t0 = None
    for dg in iter_pcap_udp(path):
        if not (is_turbine_port(dg.src_port) or is_turbine_port(dg.dst_port)):
            continue
        t0 = dg.timestamp if t0 is None else t0
        yield dg.index, dg.timestamp - t0, dg.src_ip, dg.src_port, dg.dst_ip, dg.dst_port, dg.payload, None


def decode_capture(
    path: Path,
    c2s: Optional[TurbineHuffmanDecoder],
    s2c: Optional[TurbineHuffmanDecoder],
    scrubber: Optional[Scrubber] = None,
    extra_markers: Iterable[tuple[float, str]] = (),
    tokens: Optional[dict[tuple[int, int], str]] = None,
    namer: Optional[Any] = None,
) -> tuple[list[dict[str, Any]], DecodeStats]:
    """Decode every datagram in `path` into a readable record (see module docstring)."""
    scrubber = scrubber or Scrubber()
    stats = DecodeStats()
    records: list[dict[str, Any]] = []
    rows = list(iter_capture(Path(path)))
    # Learn secrets first so even the earliest packets are scrubbed.
    for _i, _t, _sip, sport, _dip, dport, payload, _m in rows:
        # Plaintext ConnectRequest: 22-byte header with flags 0x0001 at offset 6 (see udp_server.py)
        if len(payload) > 22 and payload[6:8] == b"\x00\x01":
            scrubber.learn_from_connect_request(payload)

    # Pass 1: unframe everything and learn secrets the server sends later in the session.
    framed_rows: list[tuple[Optional[bytes], str]] = []
    for _i, _t, _sip, sport, _dip, dport, payload, marker in rows:
        if marker is not None:
            framed_rows.append((None, "marker"))
            continue
        server_is_src = is_turbine_port(sport) and not is_turbine_port(dport) or _sip == "server"
        srv_port = sport if server_is_src else dport
        if srv_port in CHAT_PORTS:
            fr, how = _unframe(payload, None)
        else:
            fr, how = _unframe(payload, s2c if server_is_src else c2s)
        if fr is not None and server_is_src:
            scrubber.learn_from_session_info(fr)
        framed_rows.append((fr, how))

    for t, text in extra_markers:
        stats.markers.append({"t": round(float(t), 3), "marker": scrubber.scrub_text(text)})
    for (idx, t, sip, sport, dip, dport, payload, marker), (framed, framing) in zip(rows, framed_rows):
        if marker is not None:
            stats.markers.append({"t": round(t, 3), "marker": scrubber.scrub_text(marker)})
            continue
        stats.datagrams += 1
        server_is_src = is_turbine_port(sport) and not is_turbine_port(dport) or sip == "server"
        direction = "S->C" if server_is_src else "C->S"
        srv_port = sport if server_is_src else dport
        channel = "chat" if srv_port in CHAT_PORTS else ("world" if srv_port == 9000 else "zone")
        stats.zones[srv_port] = stats.zones.get(srv_port, 0) + 1
        rec: dict[str, Any] = {"i": idx, "t": round(t, 3), "dir": direction, "port": srv_port, "ch": channel}

        stats.by_framing[framing] = stats.by_framing.get(framing, 0) + 1
        rec["framing"] = framing
        if framed is None:
            stats.undecoded += 1
            # Session setup (SYN/SYNACK/ACK) and chat are plaintext; keep them scrubbed.
            rec["raw"] = scrubber.scrub(payload).hex()
            records.append(rec)
            continue
        stats.decoded += 1
        framed = scrubber.scrub(framed)
        hdr = TurbineHeader.unpack_raw20(framed[:20])
        body = framed[20:]
        assert hdr is not None
        rec.update({"act": hdr.action.hex(), "flags": packet_flag_names(hdr.action), "seq": hdr.sequence_number,
                    "ack": hdr.ack_nr, "hex": framed.hex()})
        try:
            pieces, _chk = split_world_packet(hdr.action, body)
        except Exception as exc:
            # Never drop a packet silently: keep it (in `hex`) and say why it wasn't split.
            pieces = []
            stats.split_errors += 1
            rec["split_error"] = str(exc)[:200]
        if pieces:
            rec["pieces"] = [[h.hex(), d.hex()] for h, d in pieces]
            rec.update(annotate(pieces, direction, tokens, namer))
        records.append(rec)
    records.sort(key=lambda r: r["t"])
    reassemble_fragments(records, namer)
    return records, stats


# --------------------------------------------------------------------------- fragments

def fragment_info(h: bytes) -> Optional[tuple[tuple, int, int, bytes]]:
    """For a fragmented sub-object header: (group key, fragment index, fragment count, op or b"").

    Big messages are split over several sub-objects (often several packets). Layouts:
      `04 10 <ch u16> <msg u16> <fidx> <fcnt> <iid 8>`  entity messages (creations of other players...)
      `02 50 <ch u16> <msg u16> <fidx> <fcnt>`          UI messages
      `01 50 <ch u16> <fidx> <fcnt>`                    UI messages (short form)
      `02 10 <ch u16> <msg u16> <fidx> <fcnt> + 8B`     chat-server messages
      `03 50 <ch> <seq u16> <fidx> <fcnt>`              big client movement frames
    Fragment 0 carries the op after this prefix.
    """
    if len(h) < 6:
        return None
    form = h[:2]
    if form in (b"\x04\x10", b"\x04\x14") and len(h) >= 17:
        key, fidx, fcnt, op_at = (form, h[2:6], h[8:16]), h[6], h[7], 16
    elif form in (b"\x02\x50", b"\x04\x50") and len(h) >= 9:
        fidx, p = _read_varint16_be(h, 6)  # variable length: `80 ea 80 eb` = fragment 234 of 235
        fcnt, op_at = _read_varint16_be(h, p)
        key = (form, h[2:6])
    elif form == b"\x02\x10" and len(h) >= 17:
        key, fidx, fcnt, op_at = (form, h[2:6]), h[6], h[7], 16
    elif form == b"\x01\x50" and len(h) >= 7:
        key, fidx, fcnt, op_at = (form, h[2:4]), h[4], h[5], 6
    elif form == b"\x03\x50" and len(h) >= 8:
        key, fidx, fcnt, op_at = (form, h[2:5]), h[5], h[6], 7
    else:
        return None
    op = b""
    if fidx == 0 and op_at < len(h):
        op = h[op_at : op_at + (2 if h[op_at] >= 0x80 else 1)]
    return key, fidx, fcnt, op


def reassemble_fragments(records: list[dict[str, Any]], namer: Optional[Any] = None) -> int:
    """Join fragmented messages; the record holding the last fragment gets `messages` entries
    (`{form, op, iid?, data}`), and a reassembled entity creation also a `spawn` note. Returns the count."""
    pending: dict[tuple, dict[int, tuple[bytes, bytes]]] = {}
    done = 0
    for rec in records:
        for h_hex, d_hex in rec.get("pieces") or []:
            h = bytes.fromhex(h_hex)
            info = fragment_info(h)
            if info is None:
                continue
            key, fidx, fcnt, _op = info
            gkey = (rec.get("dir"), rec.get("port"), key)
            # Fragments can arrive in any order (fragment 0 is often sent after the rest).
            frags = pending.setdefault(gkey, {})
            frags[fidx] = (h, bytes.fromhex(d_hex))
            if fcnt and len(frags) == fcnt and all(i in frags for i in range(fcnt)):
                first = fragment_info(frags[0][0])
                data = b"".join(frags[i][1] for i in range(fcnt))
                msg: dict[str, Any] = {"form": key[0].hex(), "op": first[3].hex() if first else "", "fragments": fcnt,
                                       "data": data.hex()}
                if key[0] in (b"\x04\x10", b"\x04\x14"):
                    msg["iid"] = key[2].hex()
                    if first and first[3] == b"\x80\x83" and len(data) >= 13:
                        did = struct.unpack_from("<I", data, 9)[0]
                        spawn: dict[str, Any] = {"iid": key[2].hex(), "did": "0x%08x" % did, "fragments": fcnt}
                        if namer is not None:
                            name = namer(did)
                            if name:
                                spawn["name"] = name
                        rec.setdefault("spawn", []).append(spawn)
                rec.setdefault("messages", []).append(msg)
                pending.pop(gkey, None)
                done += 1
    return done


def resplit_records(records: list[dict[str, Any]], scrubber: Optional["Scrubber"] = None) -> dict[str, int]:
    """Re-split already-decoded records with the current splitter (e.g. after a splitter fix), scrub
    tokens, re-annotate and reassemble fragments. Works on a session folder without the game files."""
    scrubber = scrubber or Scrubber()
    out = {"packets": 0, "split": 0, "split_errors": 0, "reassembled": 0}
    for rec in records:
        if "hex" not in rec:
            continue
        out["packets"] += 1
        framed = scrubber.scrub(bytes.fromhex(rec["hex"]))
        rec["hex"] = framed.hex()
        for key in (
            "pieces", "split_error", "entity_moves", "ui", "spawn", "physics",
            "move", "texts", "messages", "requests", "quest_state", "quest_rewards", "strings",
        ):
            rec.pop(key, None)
        hdr = TurbineHeader.unpack_raw20(framed[:20])
        if hdr is None:
            continue
        try:
            pieces, _chk = split_world_packet(hdr.action, framed[20:])
        except Exception as exc:
            out["split_errors"] += 1
            rec["split_error"] = str(exc)[:200]
            continue
        if pieces:
            out["split"] += 1
            rec["pieces"] = [[h.hex(), d.hex()] for h, d in pieces]
            notes = annotate(pieces, rec.get("dir", ""))
            if "texts" in notes:
                notes["texts"] = [scrubber.scrub_text(t) for t in notes["texts"]]
            rec.update(notes)
    out["reassembled"] = reassemble_fragments(records)
    return out


def write_records(records: list[dict[str, Any]], out_dir: Path, max_part_bytes: int = 24 * 1024 * 1024) -> list[Path]:
    """Write records as gzip'd JSON Lines, split into parts of at most ~`max_part_bytes` (compressed),
    so each part fits GitHub's per-file upload limit."""
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    raw_fh = None
    gz = None

    def _open_next() -> None:
        nonlocal raw_fh, gz
        path = out_dir / f"packets.part{len(parts) + 1:02d}.jsonl.gz"
        parts.append(path)
        raw_fh = open(path, "wb")
        gz = gzip.GzipFile(fileobj=raw_fh, mode="wb")

    def _close() -> None:
        if gz is not None:
            gz.close()
        if raw_fh is not None:
            raw_fh.close()

    _open_next()
    # The compressor buffers internally, so flush every so often to see the real on-disk size.
    flush_every = max(64 * 1024, min(4 * 1024 * 1024, max_part_bytes))
    since_flush = 0
    for rec in records:
        line = (json.dumps(rec, separators=(",", ":")) + "\n").encode("utf-8")
        gz.write(line)  # type: ignore[union-attr]
        since_flush += len(line)
        if since_flush >= flush_every:
            gz.flush()  # type: ignore[union-attr]
            since_flush = 0
            if raw_fh.tell() > max_part_bytes:  # type: ignore[union-attr]
                _close()
                _open_next()
    _close()
    return parts
