# DDO and Asheron's Call 2: protocol comparison

DDO's engine grew out of Asheron's Call 2. [AC2RE](https://github.com/Taurolyon/AC2RE) (MIT licence)
reverse-engineered AC2 from its retail client, debug symbols and community packet captures. Where
the two line up, AC2RE gives us real names and layouts. Checked December 2026.

## Packet header flags: same bits

DDO's 4-byte action field is AC2's `NetPacket::Flag`, written big-endian. Every flag we had
identified by hand matches; `ddo_world_flow.PACKET_FLAG_NAMES` now uses AC2's names, and captures
and the message tree show them.

| DDO action | AC2 flag | What we called it |
|---|---|---|
| `00 00 00 01` | RETRANSMITTING | — |
| `00 00 00 02` | ENCRYPTED_CHECKSUM | ISAAC-keyed checksum |
| `00 00 00 04` | FRAGMENTS | data packet (sub-objects) |
| `00 00 01 00` | SERVER_SWITCH | zone init flag word |
| `00 00 08 00` | REFERRAL | zone handoff (`00 00 08 02`) |
| `00 00 10 00` | NAK | retransmit request |
| `00 00 20 00` | EMPTY_ACK | — |
| `00 00 40 00` | PAK | confirm sequence |
| `00 00 80 00` | LOGOFF | — |
| `00 01 00 00` | LOGON | SYN |
| `00 02 00 00` | WORLD_LOGON | zone handoff SYN |
| `00 04 00 00` | CONNECT | SYNACK |
| `00 08 00 00` | CONNECT_ACK | ACK |
| `00 20 00 00` | DISCONNECT | — |
| `01 00 00 00` | TIME_SYNC (f64) | server time |
| `02 00 00 00` | ECHO_REQUEST (4 bytes) | "extended time/counter word" |
| `04 00 00 00` | ECHO_RESPONSE (8 bytes) | "latency/TimeSync reply" |
| `08 00 00 00` | FLOW (6 bytes) | "telemetry" |

**Bug fixed from this:** the server's own header parser read PAK and then skipped a fixed 12 bytes
when either TIME_SYNC or ECHO_REQUEST was set, and never skipped FLOW or ECHO_RESPONSE. About a quarter
of the live client's packets carry FLOW, so the sub-objects it handed on started 6+ bytes early. It
now uses `optional_header_length`, the same order and sizes as the packet splitter.

AC2 reads the optional headers in this order: SERVER_SWITCH, LOGON_ROUTE, REFERRAL, NAK (u32 count +
ids), EMPTY_ACK (count + ids), PAK, LOGON, WORLD_LOGON, CONNECT, CONNECT_ACK, CONNECTION_ERROR,
DISCONNECT, ICMD_COMMAND, TIME_SYNC, ECHO_REQUEST, ECHO_RESPONSE, FLOW. Our splitter reads PAK before
SERVER_SWITCH and NAK and treats NAK as a fixed 8 bytes. No recorded packet has PAK together with
SERVER_SWITCH or NAK, so it hasn't mattered; if one appears, AC2's order is the reference.

## Cell ids: same parts, different packing

| | AC2 | DDO |
|---|---|---|
| Landblock X | bits 24-31 | bits 8-15 |
| Landblock Y | bits 16-23 | bits 16-23 |
| Indoor cell | bits 8-15 | u16 room after the position byte (layout `..5f`) |
| Outdoor cell / other | bits 0-7 | bits 0-7: layout flags (`df` outdoor, `5f` room, `9f`, `1f`) |
| Instance | separate stamp | bits 24-31 |

## Position updates

AC2's `PositionPack` is `time, PositionOffset (cell + offset), doMotion + heading, flags (JUMP 0x02,
CONTACT 0x04, IMPULSE 0x08), position stamp, force-position stamp, teleport stamp, [impulse velocity]`.
DDO's physics reply carries the same ideas: trailer byte 9 is `01` on the ground and `03` airborne
(contact, plus jump), and vel flag `0x40` adds the vertical speed (AC2's impulse velocity).
AC2's force-position and teleport stamps tell the client when a server position must override its
own. The per-zone "contact" byte we copy from recordings may be one of these stamps; if forced
corrections misbehave (rubber-banding), that is the place to look.

## Fragments

AC2 fragments (`BlobFragHeader_t`) are `u64 blob id, u16 count, u16 size, u16 index, u16 queue`.
DDO's `04 10` / `04 14` object fragments use channel, message, index and count fields instead; the
layout differs, so AC2's fragment code does not apply directly.
