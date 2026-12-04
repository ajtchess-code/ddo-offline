"""The UI/RPC channel (`80 bd`): interface + method calls between client and server.

Body: `00 <u16 method> <u16 interface> <u32 payload length> <payload>` (little endian). The
client's script library has one generated stub per client -> server method; each writes its
arguments in order as u32 (`2`), u64 object/data id (`4`), a property bundle (`5`) or a byte (`1`).
Server -> client messages use the same interfaces with their own method numbers (dialogue is
interface 0x8573 method 0x06, its close is 0x0a). See docs/RPC.md.

Names below are only the ones confirmed from captures; the rest stay numbered.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

INTERFACE_NAMES: dict[int, str] = {
    0x8573: "Conversation",
    0x8412: "Container",
    0x83A9: "UseItem",
    0x8A3B: "Target",
    0x86CB: "Tooltip",
    0x8B26: "Description",
    0x879E: "TimedUse",
    0x86F6: "QuestReward",
    0x86AD: "QuestEntrance",
    0x86AA: "QuestDifficulty",
    0x895A: "Inventory",
    0x85AF: "SocialFeed",
    0x83A5: "GameText",
    0x83B5: "TargetStatus",
}

METHOD_NAMES: dict[tuple[int, int], str] = {
    (0x8573, 0x01): "click_option",  # i32 option (-1 = continue), u32 dialogue id
    (0x8573, 0x06): "show_dialogue",
    (0x8573, 0x0A): "close_dialogue",
    (0x8412, 0x11): "move_item",
    (0x8412, 0x21): "close_loot",
    (0x8412, 0x33): "take_item",
    (0x8412, 0x39): "select_item",
    (0x83A9, 0x21): "use",  # u32 count, u64 item
    (0x8A3B, 0x03): "set_target",
    (0x86CB, 0x05): "request_tooltip",
    (0x8B26, 0x0B): "request_description",
    (0x879E, 0x09): "use_timed_object",
    (0x86F6, 0x05): "choose_reward",
    (0x86AD, 0x10): "enter_quest",
    (0x86AA, 0x04): "choose_difficulty",
    (0x83A5, 0x1B): "system_text",
    (0x83A5, 0x42): "area_info",
}


@dataclass(frozen=True)
class RpcCall:
    interface: int
    method: int
    payload: bytes

    @property
    def name(self) -> str:
        iface = INTERFACE_NAMES.get(self.interface, f"0x{self.interface:04X}")
        meth = METHOD_NAMES.get((self.interface, self.method), f"0x{self.method:02X}")
        return f"{iface}.{meth}"


def parse_rpc(body: bytes) -> Optional[RpcCall]:
    """Parse an `80 bd` body (starting at its version byte)."""
    if len(body) < 5 or body[0] != 0:
        return None
    method, iface = struct.unpack_from("<HH", body, 1)
    if not iface & 0x8000:
        return None
    payload = b""
    if len(body) >= 9:
        n = struct.unpack_from("<I", body, 5)[0]
        if 9 + n <= len(body):
            payload = body[9 : 9 + n]
    return RpcCall(iface, method, payload)


def used_object(call: RpcCall) -> Optional[bytes]:
    """The object a "use" call acts on, for calls that use an object (8-byte instance id)."""
    if (call.interface, call.method) == (0x879E, 0x09) and len(call.payload) >= 12:
        return call.payload[4:12]  # u32 object DID, u64 object, ...
    # UseItem.use (u32 count, u64 item) is already read from the message by the use handler.
    return None


def find_rpc(sub_body: bytes) -> Optional[RpcCall]:
    """Find and parse the first `80 bd` call in a message (header bytes, then the body)."""
    i = sub_body.find(b"\x80\xbd")
    while i != -1:
        loose = None
        for start in range(i + 2, min(i + 6, len(sub_body))):
            body = sub_body[start:]
            call = parse_rpc(body)
            if call is None:
                continue
            # Prefer the start whose payload length runs exactly to the end of the message.
            if len(body) >= 9 and 9 + struct.unpack_from("<I", body, 5)[0] == len(body):
                return call
            loose = loose or call
        if loose is not None:
            return loose
        i = sub_body.find(b"\x80\xbd", i + 2)
    return None
