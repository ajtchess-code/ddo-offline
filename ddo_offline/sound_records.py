"""Client sound cue links and embedded audio containers."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntFlag
from typing import Optional
from uuid import UUID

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

    @property
    def trailer_words(self) -> tuple[int, int]:
        return struct.unpack("<II", self.trailer)


@dataclass(frozen=True)
class VorbisStreamInfo:
    channels: int
    sample_rate: int
    final_granule: int
    page_count: int


def parse_vorbis_stream(data: bytes) -> Optional[VorbisStreamInfo]:
    """Read the first identification packet and final granule of one Ogg/Vorbis stream."""
    if len(data) < 58 or data[:7] != b"OggS\x00\x02\x00":
        return None
    if data[26:28] != bytes((1, 30)) or data[28:39] != b"\x01vorbis\x00\x00\x00\x00":
        return None
    channels, sample_rate = struct.unpack_from("<BI", data, 39)
    if not channels or not sample_rate:
        return None
    serial = data[14:18]
    offset = 0
    page_count = 0
    while offset + 27 <= len(data):
        if data[offset:offset + 5] != b"OggS\x00" or data[offset + 14:offset + 18] != serial:
            return None
        lacing_start = offset + 27
        lacing_end = lacing_start + data[offset + 26]
        if lacing_end > len(data):
            return None
        page_end = lacing_end + sum(data[lacing_start:lacing_end])
        if page_end > len(data):
            return None
        page_count += 1
        if data[offset + 5] & 4:
            (granule,) = struct.unpack_from("<q", data, offset + 6)
            if page_end == len(data) and granule >= 0:
                return VorbisStreamInfo(channels, sample_rate, granule, page_count)
            return None
        offset = page_end
    return None


@dataclass(frozen=True)
class AudioPathRecord:
    guid: UUID
    version_words: tuple[int, int]
    lists: dict[bytes, bytes]


def parse_audio_path(data: bytes) -> Optional[AudioPathRecord]:
    """Read the GUID, version words and typed LIST chunks from a RIFF DMAP."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"DMAP":
        return None
    if struct.unpack_from("<I", data, 4)[0] != len(data) - 8:
        return None
    offset = 12
    guid = None
    version_words = None
    lists = {}
    while offset + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        offset = end + (size & 1)
        if offset > len(data):
            return None
        if tag == b"guid" and size == 16:
            guid = UUID(bytes_le=data[start:end])
        elif tag == b"vers" and size == 8:
            version_words = struct.unpack_from("<II", data, start)
        elif tag == b"LIST" and size >= 4:
            list_type = data[start:start + 4]
            if list_type in lists:
                return None
            lists[list_type] = data[start + 4:end]
    if offset != len(data) or guid is None or version_words is None:
        return None
    return AudioPathRecord(guid, version_words, lists)


@dataclass(frozen=True)
class AudioPathSpatialBuffer:
    algorithm_guid: UUID
    position: tuple[float, float, float]
    velocity: tuple[float, float, float]
    inside_cone_angle: int
    outside_cone_angle: int
    cone_orientation: tuple[float, float, float]
    cone_outside_volume: int
    min_distance: float
    max_distance: float
    mode: int


def parse_audio_path_spatial_buffer(data: bytes) -> Optional[AudioPathSpatialBuffer]:
    """Read a Windows-layout algorithm GUID followed by a DirectSound DS3DBUFFER."""
    if len(data) != 80:
        return None
    size, *values = struct.unpack_from("<I6fII3fiffI", data, 16)
    if size != len(data) - 16:
        return None
    return AudioPathSpatialBuffer(
        UUID(bytes_le=data[:16]), tuple(values[:3]), tuple(values[3:6]),
        values[6], values[7], tuple(values[8:11]), *values[11:],
    )


class DirectSoundBufferFlags(IntFlag):
    CTRL3D = 0x00000010
    CTRLFREQUENCY = 0x00000020
    CTRLPAN = 0x00000040
    CTRLVOLUME = 0x00000080
    GLOBALFOCUS = 0x00008000
    MUTE3DATMAXDISTANCE = 0x00020000
    LOCDEFER = 0x00040000


@dataclass(frozen=True)
class AudioPathPort:
    guid: UUID
    channel_start: int
    channel_count: int
    flags: int
    valid_parameters: int
    voices: int
    channel_groups: int
    audio_channels: int
    sample_rate: int
    effect_flags: int
    shared: bool
    features: int


def parse_audio_path_port(path: AudioPathRecord) -> Optional[AudioPathPort]:
    """Read the port header and serialized DMUS_PORTPARAMS8."""
    configs = _riff_chunk_index(path.lists.get(b"pcsl", b"")) or {}
    config = _typed_riff_chunks(configs.get(b"LIST", b""), b"pcfl")
    header = config.get(b"pcfh", b"")
    params = config.get(b"pprh", b"")
    if len(header) != 28 or len(params) != 36:
        return None
    start, count, flags = struct.unpack_from("<III", header, 16)
    size, valid, voices, groups, channels, rate, effects, shared, features = struct.unpack("<9I", params)
    if size != len(params) or shared not in (0, 1):
        return None
    return AudioPathPort(
        UUID(bytes_le=header[:16]), start, count, flags, valid, voices, groups,
        channels, rate, effects, bool(shared), features,
    )


@dataclass(frozen=True)
class AudioPathRouting:
    name: str
    channel_start: int
    channel_count: int
    buffer_guid: UUID
    buffer_flags: DirectSoundBufferFlags
    buffer_channels: int
    buffer_ids: tuple[int, ...]
    spatial_data: Optional[bytes]

    @property
    def spatial_buffer(self) -> Optional[AudioPathSpatialBuffer]:
        return parse_audio_path_spatial_buffer(self.spatial_data) if self.spatial_data else None


def _riff_chunk_index(data: bytes) -> Optional[dict[bytes, bytes]]:
    chunks = {}
    offset = 0
    while offset + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        offset = end + (size & 1)
        if offset > len(data) or tag in chunks:
            return None
        chunks[tag] = data[start:end]
    return chunks if offset == len(data) else None


@dataclass(frozen=True)
class WavePcmInfo:
    channels: int
    sample_rate: int
    bits_per_sample: int
    frame_count: int
    metadata_chunks: dict[bytes, bytes]


def parse_wave_pcm(data: bytes) -> Optional[WavePcmInfo]:
    """Read the PCM format and frame count, preserving auxiliary RIFF chunks."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    if struct.unpack_from("<I", data, 4)[0] != len(data) - 8:
        return None
    chunks = _riff_chunk_index(data[12:])
    if chunks is None:
        return None
    fmt = chunks.pop(b"fmt ", b"")
    samples = chunks.pop(b"data", None)
    if len(fmt) not in (16, 18) or samples is None or fmt[16:] not in (b"", b"\0\0"):
        return None
    encoding, channels, rate, byte_rate, alignment, bits = struct.unpack_from("<HHIIHH", fmt)
    if encoding != 1 or not channels or not rate or not bits or bits % 8:
        return None
    if alignment != channels * (bits // 8) or byte_rate != rate * alignment or len(samples) % alignment:
        return None
    return WavePcmInfo(channels, rate, bits, len(samples) // alignment, chunks)


@dataclass(frozen=True)
class WaveSamplerLoop:
    cue_id: int
    loop_type: int
    start_frame: int
    end_frame: int
    fraction: int
    play_count: int


@dataclass(frozen=True)
class WaveSamplerInfo:
    sample_period_ns: int
    midi_unity_note: int
    loops: tuple[WaveSamplerLoop, ...]


def parse_wave_sampler(data: bytes) -> Optional[WaveSamplerInfo]:
    """Read a WAVE sampler header and its loop table."""
    if len(data) < 36:
        return None
    period, note = struct.unpack_from("<II", data, 8)
    count, sampler_bytes = struct.unpack_from("<II", data, 28)
    end = 36 + 24 * count
    if end + sampler_bytes != len(data):
        return None
    loops = tuple(WaveSamplerLoop(*entry) for entry in struct.iter_unpack("<6I", data[36:end]))
    return WaveSamplerInfo(period, note, loops)


def parse_wave_cue_offsets(data: bytes) -> Optional[dict[int, int]]:
    """Return cue IDs and frame offsets for cues addressing the PCM data chunk."""
    if len(data) < 4:
        return None
    (count,) = struct.unpack_from("<I", data)
    end = 4 + 24 * count
    if end > len(data) or any(data[end:]):
        return None
    offsets = {}
    for cue_id, _, chunk, chunk_start, block_start, frame in struct.iter_unpack("<II4sIII", data[4:end]):
        if chunk != b"data" or chunk_start or block_start or cue_id in offsets:
            return None
        offsets[cue_id] = frame
    return offsets


@dataclass(frozen=True)
class BroadcastWaveInfo:
    description: str
    originator: str
    originator_reference: str
    origination_date: str
    origination_time: str
    time_reference: int
    version: int
    umid: Optional[bytes]
    coding_history: str


def parse_broadcast_wave_info(data: bytes) -> Optional[BroadcastWaveInfo]:
    """Decode the fixed Broadcast Wave extension and optional coding history."""
    if len(data) < 602:
        return None
    description, originator, reference, date, time, clock, version = struct.unpack_from(
        "<256s32s32s10s8sQH", data
    )
    if version not in (0, 1, 2):
        return None
    fields = (description, originator, reference, date, time)
    try:
        text = tuple(value.split(b"\0", 1)[0].decode("ascii").rstrip() for value in fields)
        history = data[602:].rstrip(b"\0").decode("ascii")
    except UnicodeDecodeError:
        return None
    return BroadcastWaveInfo(*text, clock, version, data[348:412] if version else None, history)


@dataclass(frozen=True)
class WaveRegionMetadata:
    media_id: bytes
    name: str
    region_data: bytes


def parse_wave_region(chunks: dict[bytes, bytes]) -> Optional[WaveRegionMetadata]:
    """Read the single-region variant with a matching umid chunk."""
    data = chunks.get(b"regn", b"")
    media_id = chunks.get(b"umid", b"")
    if len(data) != 92 or data[:4] != b"\x01\0\0\0" or data[4:28] != media_id:
        return None
    name_length = data[60]
    if name_length > 31:
        return None
    try:
        name = data[61:61 + name_length].decode("ascii")
    except UnicodeDecodeError:
        return None
    return WaveRegionMetadata(media_id, name, data[28:60])


def _typed_riff_chunks(data: bytes, kind: bytes) -> dict[bytes, bytes]:
    if data[:4] != kind:
        return {}
    return _riff_chunk_index(data[4:]) or {}


def parse_wave_info_tags(data: bytes) -> dict[bytes, str]:
    """Read RIFF INFO text tags, retaining their FourCC keys."""
    return {
        tag: value.split(b"\0", 1)[0].decode("ascii", errors="replace")
        for tag, value in _typed_riff_chunks(data, b"INFO").items()
    }


def parse_wave_cue_labels(data: bytes) -> Optional[dict[int, str]]:
    """Read labels in an associated-data LIST and index them by cue ID."""
    if data[:4] != b"adtl":
        return None
    labels = {}
    offset = 4
    while offset + 8 <= len(data):
        tag, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        offset = end + (size & 1)
        if offset > len(data):
            return None
        if tag != b"labl":
            continue
        if size < 5:
            return None
        (cue_id,) = struct.unpack_from("<I", data, start)
        if cue_id in labels:
            return None
        labels[cue_id] = data[start + 4:end].split(b"\0", 1)[0].decode("ascii", errors="replace")
    return labels if offset == len(data) else None


def parse_audio_path_routing(path: AudioPathRecord) -> Optional[AudioPathRouting]:
    """Read the single-route DMAP layout observed in the installed sound archive."""
    names = _riff_chunk_index(path.lists.get(b"UNFO", b"")) or {}
    configs = _riff_chunk_index(path.lists.get(b"pcsl", b"")) or {}
    config = _typed_riff_chunks(configs.get(b"LIST", b""), b"pcfl")
    channels = _typed_riff_chunks(config.get(b"LIST", b""), b"pchl")
    route = channels.get(b"pchh", b"")
    buffers = _riff_chunk_index(path.lists.get(b"dbfl", b"")) or {}
    buffer_header = buffers.get(b"ddah", b"")
    buffer = _typed_riff_chunks(buffers.get(b"RIFF", b""), b"DSBC")
    description = buffer.get(b"dsbd", b"")
    ids = buffer.get(b"bsid", b"")
    if len(route) != 32 or len(buffer_header) != 20 or len(description) != 20 or len(ids) % 4:
        return None
    guid_bytes = route[16:]
    if guid_bytes != buffer_header[:16] or guid_bytes != buffer.get(b"guid"):
        return None
    try:
        name = names.get(b"UNAM", b"").decode("utf-16-le").rstrip("\x00")
    except UnicodeDecodeError:
        return None
    start, count = struct.unpack_from("<II", route)
    flags, buffer_channels = struct.unpack_from("<II", description)
    return AudioPathRouting(
        name, start, count, UUID(bytes_le=guid_bytes), DirectSoundBufferFlags(flags), buffer_channels,
        tuple(value for (value,) in struct.iter_unpack("<I", ids)), buffer.get(b"ds3d"),
    )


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
    elif len(audio) >= 12 and audio.startswith(b"RIFF") and audio[8:12] in (b"WAVE", b"DMAP"):
        if struct.unpack_from("<I", audio, 4)[0] + 8 != size:
            return None
        container = audio[8:12].decode("ascii")
    else:
        return None
    return SoundRecord(did, container, audio, data[8 + size:])
