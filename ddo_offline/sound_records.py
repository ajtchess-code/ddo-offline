"""Client sound cue links and embedded audio containers."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

from .graphics_records import parse_sound_info


def sound_cue_media_did(data: bytes) -> Optional[int]:
    """Read the verified media link in a 32-byte general DAT sound cue."""
    cue = parse_sound_info(data)
    return cue.wave if cue and cue.did >> 24 == 0x2A and cue.wave >> 24 == 0x0A else None


@dataclass(frozen=True)
class SoundRecord:
    did: int
    container: str
    audio: bytes
    trailer: bytes


def parse_sound_record(data: bytes) -> Optional[SoundRecord]:
    """Split a sound DAT record into its ID, encoded audio, and eight trailing bytes."""
    if len(data) < 20:
        return None
    did, size = struct.unpack_from("<II", data)
    if did >> 24 != 0x0A or 8 + size + 8 != len(data):
        return None
    audio = data[8:8 + size]
    if audio.startswith(b"OggS"):
        container = "Ogg"
    elif audio.startswith(b"RIFF") and audio[8:12] == b"WAVE":
        if struct.unpack_from("<I", audio, 4)[0] + 8 != size:
            return None
        container = "WAVE"
    else:
        return None
    return SoundRecord(did, container, audio, data[8 + size:])
