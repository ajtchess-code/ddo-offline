"""Turbine Engine v2 C->S Huffman packet decompressor loaded directly from client_general.dat.

Locates the Client->Server compression codebook in `client_general.dat` by its 16-byte
GUID (sent by dndclient64.exe in ACK, e.g. 5900C604-0D87-44A7-AFC5-1CBFB3DDBE97),
parses the 32,496-leaf Huffman codebook, and decompresses live compressed World C->S
UDP datagrams into standard raw20 Turbine packets.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Optional

# Live DDO World Huffman dictionary GUIDs located inside client_general.dat:
#   0x176BC10 -> Client->Server codebook (32,496 leaves)
#   0x17D4588 -> Server->Client codebook (32,628 leaves)
DDO_WORLD_C2S_GUID = bytes.fromhex("04c60059870da744afc51cbfb3ddbe97")
DDO_WORLD_S2C_GUID = bytes.fromhex("ec1f0883d99aa841868682314a8c1b3e")


class TurbineHuffmanDecoder:
    """Bit-level Huffman trie decoder for Turbine Engine v2 compressed UDP packets."""

    def __init__(self, trie: list, leaf_count: int, guid: bytes = DDO_WORLD_C2S_GUID) -> None:
        self._trie = trie
        self.leaf_count = leaf_count
        self.guid = guid

    @classmethod
    def from_client_general_dat(
        cls,
        dat_path: str | Path,
        guid: bytes = DDO_WORLD_C2S_GUID,
    ) -> Optional["TurbineHuffmanDecoder"]:
        """Locate the Huffman codebook matching `guid` inside `client_general.dat` and load it.

        Uses indexed DAT lookup (`0x0E010000` / `0x0E010001`) + `parse_huffman_tree` first for
        near-instant loading, falling back to a streaming GUID scan for raw/stripped fixtures.
        """
        path = Path(dat_path)
        if not path.exists():
            return None

        # Fast path: read directly from indexed 0x0E010000 / 0x0E010001 records in client_general.dat
        try:
            from .dat_reader import TurbineDatArchive
            from .graphics_records import parse_compression_table, parse_huffman_tree

            with TurbineDatArchive(path) as arc:
                for did in (0x0E010000, 0x0E010001):
                    entry = arc.find_entry(did)
                    if entry is None:
                        continue
                    raw_rec = arc.read_entry_data(entry, decompress=True)
                    tbl = parse_compression_table(raw_rec)
                    if tbl is not None and tbl.guid_b == guid and tbl.has_table:
                        tree = parse_huffman_tree(tbl)
                        if tree is not None and tree.leaves:
                            trie: list = [None, None, None]
                            for leaf in tree.leaves:
                                node = trie
                                for bit_i in range(leaf.bit_length):
                                    bit = (leaf.code >> bit_i) & 1
                                    if node[bit] is None:
                                        node[bit] = [None, None, None]
                                    node = node[bit]
                                node[2] = leaf.symbol
                            return cls(trie=trie, leaf_count=len(tree.leaves), guid=guid)
        except Exception:
            pass

        # Fallback: stream-search in 4MB overlapping chunks (for non-archive test fixtures)
        chunk_size = 4 * 1024 * 1024
        found_offset = -1
        with open(path, "rb") as fp:
            file_pos = 0
            overlap = b""
            while True:
                buf = fp.read(chunk_size)
                if not buf:
                    break
                combined = overlap + buf
                idx = combined.find(guid)
                if idx != -1:
                    found_offset = file_pos - len(overlap) + idx
                    break
                overlap = combined[-32:]
                file_pos += len(buf)

            if found_offset == -1:
                return None

            # Codebook header starts immediately after the 16-byte GUID:
            #   uint32 u0, uint32 u1, uint32 total_bytes, uint32 node_count (2*leaves - 1)
            fp.seek(found_offset + 16)
            _u0, _u1, total_bytes, node_count = struct.unpack("<IIII", fp.read(16))
            raw = fp.read(total_bytes + 65536)

        trie: list = [None, None, None]
        pos = 0
        leaves = 0
        max_len = len(raw)

        while leaves < node_count and pos + 4 <= max_len:
            flag = raw[pos]
            if flag != 1:
                # Reached the internal-node section after all (node_count + 1) // 2 leaves
                break
            pos += 1
            slen = raw[pos]
            pos += 1
            sym = raw[pos : pos + slen]
            pos += slen
            blen = raw[pos]
            pos += 1
            cbytes = (blen >> 3) + 1
            code = int.from_bytes(raw[pos : pos + cbytes], "little")
            pos += cbytes

            node = trie
            for bit_i in range(blen):
                bit = (code >> bit_i) & 1
                if node[bit] is None:
                    node[bit] = [None, None, None]
                node = node[bit]
            node[2] = sym
            leaves += 1

        if leaves == 0:
            return None
        return cls(trie=trie, leaf_count=leaves, guid=guid)

    def decompress(self, packet: bytes) -> Optional[bytes]:
        """Decompress a Turbine v2 compressed datagram (<sid_2B> <flags_byte> <bitstream>).

        Returns a reconstructed raw20 packet (<sid_2B> <18B header rest> <payload>), or None
        if decoding fails.
        """
        if len(packet) < 4:
            return None
        # Bit 0 of byte 2 must be 1 for compressed packets
        if (packet[2] & 0x01) == 0:
            return None

        body = packet[2:]
        pad_bits = (body[0] & 0x0F) >> 1
        total_bits = len(body) * 8 - pad_bits
        if total_bits <= 4:
            return None

        out = bytearray(packet[:2])
        trie = self._trie
        node = trie
        for bit_idx in range(4, total_bits):
            bit = (body[bit_idx >> 3] >> (bit_idx & 7)) & 1
            nxt = node[bit]
            if nxt is None:
                return None
            node = nxt
            sym = node[2]
            if sym is not None:
                out.extend(sym)
                node = trie

        return bytes(out)
