"""Pure-stdlib Turbine `client_surface.dat` (`0x41xxxxxx`) icon decoder -> PNG bytes.

Decodes official DDO item & DDO Store icons (`105x105` high-res Store art and `36x36`
inventory icons) directly from the user's installed `client_surface.dat` with zero
external dependencies (supports `D3DFMT_R8G8B8`, `D3DFMT_A8R8G8B8`, `D3DFMT_X8R8G8B8`,
`D3DFMT_A8`, `DXT1`, `DXT3`, and `DXT5`).
"""

from __future__ import annotations

import struct
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .dat_reader import TurbineDatArchive

D3DFMT_R8G8B8 = 20
D3DFMT_A8R8G8B8 = 21
D3DFMT_X8R8G8B8 = 22
D3DFMT_A8 = 28
SURFACE_JPEG = 500
D3DFMT_DXT1 = 0x31545844  # 'DXT1'
D3DFMT_DXT3 = 0x33545844  # 'DXT3'
D3DFMT_DXT5 = 0x35545844  # 'DXT5'

# Verified official DDO client_surface.dat `0x41xxxxxx` icon DataIDs for the Offline DDO Store
# (105x105 official Store art straight from the user's client_surface.dat!).
STORE_ITEM_ICON_DIDS: dict[str, int] = {
    "supreme_tome_8": 0x4102AEC6,       # 105x105 Golden Tome of Supreme Ability (damask plaque)
    "tome_cha_8": 0x4102AE84,           # 105x105 Red +8 Tome of Charisma (damask plaque)
    "tome_con_8": 0x4102AE78,           # 105x105 Green +8 Tome of Constitution (damask plaque)
    "tome_str_8": 0x4102AE80,           # 105x105 Bronze +8 Tome of Strength (damask plaque)
    "tome_dex_8": 0x4102AE7C,           # 105x105 Olive +8 Tome of Dexterity (damask plaque)
    "tome_int_8": 0x4102AEA8,           # 105x105 Blue +8 Tome of Intelligence (damask plaque)
    "tome_wis_8": 0x4102AE88,           # 105x105 Purple +8 Tome of Wisdom (damask plaque)
    "astral_coffer": 0x4105A591,        # 105x105 Astral Traveler art
    "ottos_heroic_box": 0x41036F9D,     # 105x105 Stone of Experience / Otto's Box
    "sovereign_xp_elixir": 0x4103C153,  # 105x105 Sovereign II Experience Elixir
    "greater_xp_elixir": 0x4102AF84,    # 105x105 Greater Experience Elixir
    "rest_eladrin": 0x4102AF71,         # 105x105 Rest of the Eladrin / Spirit Cake
    "major_mnemonic": 0x4102AE54,       # 105x105 Major Mnemonic Enhancer Flask
    "tp_harbor": 0x4102AEC0,            # 105x105 Sealed Charter Scroll
    "tp_marketplace": 0x4102AEC0,       # 105x105 Sealed Charter Scroll
    "tp_korthos": 0x4102AEC0,           # 105x105 Sealed Charter Scroll
    "tp_hall_of_heroes": 0x41009998,    # 105x105 Sigil of Stormreach
    "tp_jorasco": 0x4102AEC0,           # 105x105 Sealed Charter Scroll
    "tp_cannith": 0x4102AEC0,           # 105x105 Sealed Charter Scroll
    "tp_grotto": 0x41009998,            # 105x105 Sigil of Stormreach
    "true_heart_wood": 0x4102BD8F,      # 105x105 Heroic True Heart of Wood
    "lesser_heart_20": 0x4102BD8F,      # 105x105 Lesser Heart of Wood
    "bag_ingredients": 0x4101FF22,      # 36x36 Ingredients Bag
    "shared_bank_upgrade": 0x41009945,  # 105x105 Vault of the Restless / Shared Bank
    "gold_chest_10k": 0x4102AEAC,       # 105x105 Golden DDO Medallion / Vault Gold
    "account_all_unlocked": 0x4102AEBC, # 105x105 Sparkling Sapphire VIP Gem
}


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_rgba_to_png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """Encode raw top-down RGBA (`width * height * 4` bytes) to a valid PNG image."""
    stride = width * 4
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # PNG filter type 0 (None)
        start = y * stride
        rows.extend(rgba[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8-bit RGBA
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _rgb565_to_rgb(c: int) -> tuple[int, int, int]:
    r = ((c >> 11) & 0x1F) * 255 // 31
    g = ((c >> 5) & 0x3F) * 255 // 63
    b = (c & 0x1F) * 255 // 31
    return r, g, b


def _decode_dxt_blocks(width: int, height: int, data: bytes, fmt: int) -> bytearray:
    """Decode DXT1, DXT3, or DXT5 block-compressed pixel data into RGBA bytes."""
    out = bytearray(width * height * 4)
    bw = max(1, (width + 3) // 4)
    bh = max(1, (height + 3) // 4)
    block_size = 8 if fmt == D3DFMT_DXT1 else 16
    pos = 0
    for by in range(bh):
        for bx in range(bw):
            if pos + block_size > len(data):
                break
            alpha_vals = [255] * 16
            color_off = pos
            if fmt == D3DFMT_DXT3:
                for i in range(8):
                    byte = data[pos + i]
                    alpha_vals[2 * i] = (byte & 0x0F) * 17
                    alpha_vals[2 * i + 1] = ((byte >> 4) & 0x0F) * 17
                color_off = pos + 8
            elif fmt == D3DFMT_DXT5:
                a0, a1 = data[pos], data[pos + 1]
                pal = [a0, a1, 0, 0, 0, 0, 0, 0]
                if a0 > a1:
                    for k in range(1, 7):
                        pal[k + 1] = ((7 - k) * a0 + k * a1) // 7
                else:
                    for k in range(1, 5):
                        pal[k + 1] = ((5 - k) * a0 + k * a1) // 5
                    pal[6] = 0
                    pal[7] = 255
                bits = int.from_bytes(data[pos + 2 : pos + 8], "little")
                for i in range(16):
                    alpha_vals[i] = pal[(bits >> (3 * i)) & 0x07]
                color_off = pos + 8

            c0, c1, cbits = struct.unpack_from("<HHI", data, color_off)
            r0, g0, b0 = _rgb565_to_rgb(c0)
            r1, g1, b1 = _rgb565_to_rgb(c1)
            colors = [
                (r0, g0, b0, 255),
                (r1, g1, b1, 255),
                (0, 0, 0, 255),
                (0, 0, 0, 255),
            ]
            if fmt != D3DFMT_DXT1 or c0 > c1:
                colors[2] = ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255)
                colors[3] = ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255)
            else:
                colors[2] = ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255)
                colors[3] = (0, 0, 0, 0)

            for py in range(4):
                y = by * 4 + py
                if y >= height:
                    continue
                for px in range(4):
                    x = bx * 4 + px
                    if x >= width:
                        continue
                    idx = py * 4 + px
                    ci = (cbits >> (2 * idx)) & 0x03
                    r, g, b, ca = colors[ci]
                    a = ca if fmt == D3DFMT_DXT1 else alpha_vals[idx]
                    o = (y * width + x) * 4
                    out[o] = r
                    out[o + 1] = g
                    out[o + 2] = b
                    out[o + 3] = a
            pos += block_size
    return out


@dataclass(frozen=True)
class SurfaceRecord:
    did: int
    flags: int
    width: int
    height: int
    pixel_format: int
    pixels: bytes


def parse_surface_record(data: bytes) -> Optional[SurfaceRecord]:
    """Read the 24-byte surface header and its exact payload."""
    if len(data) < 24:
        return None
    did, flags, width, height, pixel_format, size = struct.unpack_from("<6I", data)
    if did >> 24 != 0x41 or size != len(data) - 24:
        return None
    return SurfaceRecord(did, flags, width, height, pixel_format, data[24:])


def extract_surface_jpeg(data: bytes) -> Optional[bytes]:
    """Extract the original JPEG from a format-500 surface."""
    surface = parse_surface_record(data)
    if surface and surface.pixel_format == SURFACE_JPEG:
        if surface.pixels.startswith(b"\xff\xd8\xff") and surface.pixels.endswith(b"\xff\xd9"):
            return surface.pixels
    return None


def decode_surface_record_to_png(dec: bytes) -> Optional[bytes]:
    """Decode a decompressed `0x41xxxxxx` surface entry into PNG bytes."""
    if dec.startswith(b"\x89PNG\r\n\x1a\n"):
        return dec
    surface = parse_surface_record(dec)
    if surface is None:
        return None
    width, height = surface.width, surface.height
    if width == 0 or height == 0 or width > 2048 or height > 2048:
        return None
    d3dfmt, pix = surface.pixel_format, surface.pixels
    if d3dfmt == D3DFMT_A8:
        if len(pix) != width * height:
            return None
        rgba = bytearray(len(pix) * 4)
        rgba[3::4] = pix
        return encode_rgba_to_png(width, height, rgba)
    if d3dfmt in (D3DFMT_A8R8G8B8, D3DFMT_X8R8G8B8):
        need = width * height * 4
        if len(pix) < need:
            return None
        rgba = bytearray(need)
        # Convert BGRA -> RGBA (and force opaque alpha for X8R8G8B8)
        if d3dfmt == D3DFMT_A8R8G8B8:
            rgba[0::4] = pix[2:need:4]
            rgba[1::4] = pix[1:need:4]
            rgba[2::4] = pix[0:need:4]
            rgba[3::4] = pix[3:need:4]
        else:
            rgba[0::4] = pix[2:need:4]
            rgba[1::4] = pix[1:need:4]
            rgba[2::4] = pix[0:need:4]
            rgba[3::4] = b"\xff" * (width * height)
        return encode_rgba_to_png(width, height, rgba)
    if d3dfmt == D3DFMT_R8G8B8:
        need = width * height * 3
        if len(pix) < need:
            return None
        rgba = bytearray(width * height * 4)
        rgba[0::4] = pix[2:need:3]
        rgba[1::4] = pix[1:need:3]
        rgba[2::4] = pix[0:need:3]
        rgba[3::4] = b"\xff" * (width * height)
        return encode_rgba_to_png(width, height, rgba)
    if d3dfmt in (D3DFMT_DXT1, D3DFMT_DXT3, D3DFMT_DXT5):
        block_size = 8 if d3dfmt == D3DFMT_DXT1 else 16
        required = ((width + 3) // 4) * ((height + 3) // 4) * block_size
        if len(pix) < required:
            return None
        rgba = _decode_dxt_blocks(width, height, pix, d3dfmt)
        return encode_rgba_to_png(width, height, rgba)
    return None


class DatIconProvider:
    """Thread-safe lazy loader & PNG cache for official DDO `client_surface.dat` icons."""

    def __init__(self, ddo_install_dir: Optional[Path] = None) -> None:
        self.ddo_install_dir = Path(ddo_install_dir) if ddo_install_dir else None
        self._lock = threading.Lock()
        self._surface_archive: Optional[TurbineDatArchive] = None
        self._gamelogic_archive: Optional[TurbineDatArchive] = None
        self._png_cache: dict[int, Optional[bytes]] = {}
        self._entity_icon_cache: dict[int, Optional[int]] = {}

    def _find_dat(self, filename: str) -> Optional[Path]:
        candidates: list[Path] = []
        if self.ddo_install_dir is not None:
            candidates.append(self.ddo_install_dir / filename)
        candidates.append(
            Path(r"C:\Program Files (x86)\StandingStoneGames\Dungeons & Dragons Online") / filename
        )
        for p in candidates:
            if p.exists():
                return p
        return None

    def _get_surface(self) -> Optional[TurbineDatArchive]:
        if self._surface_archive is None:
            p = self._find_dat("client_surface.dat")
            if p is not None:
                arch = TurbineDatArchive(p)
                arch.open()
                self._surface_archive = arch
        return self._surface_archive

    def _get_gamelogic(self) -> Optional[TurbineDatArchive]:
        if self._gamelogic_archive is None:
            p = self._find_dat("client_gamelogic.dat")
            if p is not None:
                arch = TurbineDatArchive(p)
                arch.open()
                self._gamelogic_archive = arch
        return self._gamelogic_archive

    def get_icon_png(self, icon_did: int) -> Optional[bytes]:
        """Return cached PNG bytes for a `0x41xxxxxx` surface DataID, or None."""
        if (icon_did >> 24) != 0x41:
            return None
        with self._lock:
            if icon_did in self._png_cache:
                return self._png_cache[icon_did]
            arch = self._get_surface()
            if arch is None:
                return None
            entry = arch.find_entry(icon_did)
            if entry is None:
                self._png_cache[icon_did] = None
                return None
            try:
                dec = arch.read_entry_data(entry, decompress=True)
                png = decode_surface_record_to_png(dec)
            except Exception:
                png = None
            if len(self._png_cache) > 512:
                self._png_cache.clear()
            self._png_cache[icon_did] = png
            return png

    def resolve_entity_icon_did(self, entity_did: int) -> Optional[int]:
        """Look up the best `0x41xxxxxx` icon DataID (preferring 105x105) for a `0x70`/`0x79` item."""
        tmpl = 0x79000000 | (entity_did & 0x00FFFFFF)
        with self._lock:
            if tmpl in self._entity_icon_cache:
                return self._entity_icon_cache[tmpl]
            gl = self._get_gamelogic()
            surf = self._get_surface()
            if gl is None or surf is None:
                return None
            entry = gl.find_entry(tmpl)
            if entry is None:
                self._entity_icon_cache[tmpl] = None
                return None
            try:
                raw = gl.read_entry_data(entry, decompress=True)
            except Exception:
                self._entity_icon_cache[tmpl] = None
                return None
            # Prefer the largest valid square icon referenced in the weenie (105x105 > 36x36)
            best_did: Optional[int] = None
            best_area = 0
            seen: set[int] = set()
            for i in range(0, len(raw) - 3):
                if raw[i + 3] != 0x41:
                    continue
                cand = struct.unpack_from("<I", raw, i)[0]
                if cand in seen:
                    continue
                seen.add(cand)
                se = surf.find_entry(cand)
                if se is None:
                    continue
                try:
                    sdec = surf.read_entry_data(se, decompress=True)
                except Exception:
                    continue
                if len(sdec) < 24:
                    continue
                _d, _v, w, h, fmt, _dl = struct.unpack_from("<IIIIII", sdec, 0)
                if 16 <= w <= 256 and 16 <= h <= 256 and fmt in (
                    D3DFMT_R8G8B8,
                    D3DFMT_A8R8G8B8,
                    D3DFMT_X8R8G8B8,
                    D3DFMT_A8,
                    D3DFMT_DXT1,
                    D3DFMT_DXT3,
                    D3DFMT_DXT5,
                ):
                    area = w * h
                    if area > best_area:
                        best_area = area
                        best_did = cand
            if len(self._entity_icon_cache) > 512:
                self._entity_icon_cache.clear()
            self._entity_icon_cache[tmpl] = best_did
            return best_did

    def close(self) -> None:
        with self._lock:
            for arch in (self._surface_archive, self._gamelogic_archive):
                if arch is not None:
                    try:
                        arch.close()
                    except Exception:
                        pass
            self._surface_archive = None
            self._gamelogic_archive = None
