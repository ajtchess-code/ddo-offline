import struct
import unittest
from uuid import UUID

from ddo_offline.sound_records import (
    parse_audio_path,
    parse_audio_path_spatial_buffer,
    parse_sound_record,
    parse_vorbis_stream,
    parse_wave_cue_offsets,
    parse_wave_pcm,
    parse_wave_sampler,
    sound_cue_media_did,
)


class SoundRecordTests(unittest.TestCase):
    def test_cue_links_to_a_different_media_id(self):
        cue = struct.pack("<I", 0x2A003D5F) + bytes(24) + struct.pack("<I", 0x0A0053DA)
        self.assertEqual(sound_cue_media_did(cue), 0x0A0053DA)
        self.assertIsNone(sound_cue_media_did(cue[:-1]))

    def test_ogg_and_wave_payloads_exclude_trailing_metadata(self):
        wave = b"RIFF" + struct.pack("<I", 12) + b"WAVEdata" + struct.pack("<I", 0)
        ogg = b"OggS" + bytes(24)
        for container, payload in (("WAVE", wave), ("Ogg", ogg)):
            with self.subTest(container=container):
                data = struct.pack("<II", 0x0A0053DA, len(payload)) + payload + bytes(8)
                record = parse_sound_record(data)
                self.assertEqual((record.container, record.audio, record.trailer), (container, payload, bytes(8)))
                self.assertIsNone(parse_sound_record(data[:-1]))


    def test_dmap_audio_path(self):
        guid = UUID("86dc1b55-ec8b-405a-a8a3-8d78c28c0e37")
        chunks = b"guid" + struct.pack("<I", 16) + guid.bytes_le
        chunks += b"vers" + struct.pack("<III", 8, 0x10000, 0)
        chunks += b"LIST" + struct.pack("<I", 5) + b"dbflX\0"
        payload = b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"DMAP" + chunks
        record = parse_sound_record(struct.pack("<II", 0x0A0000C2, len(payload))
                                    + payload + struct.pack("<II", 10, 0))
        self.assertEqual((record.container, record.trailer_words), ("DMAP", (10, 0)))
        path = parse_audio_path(record.audio)
        self.assertEqual((path.guid, path.version_words), (guid, (0x10000, 0)))
        self.assertEqual(path.lists, {b"dbfl": b"X"})
        self.assertIsNone(parse_audio_path(payload[:-1]))


    def test_dmap_spatial_fields(self):
        algorithm = UUID("c241333f-1c1b-11d2-94f5-00c04fc28aca")
        data = algorithm.bytes_le + struct.pack(
            "<I6fII3fiffI", 64, 1, 2, 3, 4, 5, 6, 90, 180, 0, 0, 1, -100, 1, 100, 2
        )
        spatial = parse_audio_path_spatial_buffer(data)
        self.assertEqual(spatial.algorithm_guid, algorithm)
        self.assertEqual((spatial.position, spatial.velocity), ((1, 2, 3), (4, 5, 6)))
        self.assertEqual((spatial.inside_cone_angle, spatial.outside_cone_angle), (90, 180))
        self.assertEqual((spatial.cone_orientation, spatial.cone_outside_volume), ((0, 0, 1), -100))
        self.assertEqual((spatial.min_distance, spatial.max_distance, spatial.mode), (1, 100, 2))
        self.assertIsNone(parse_audio_path_spatial_buffer(data[:-1]))


    def test_vorbis_stream_page_bounds_and_final_granule(self):
        def page(flags, granule, index, payload):
            return (struct.pack("<4sBBqIIIBB", b"OggS", 0, flags, granule, 42, index, 0, 1, len(payload))
                    + payload)

        ident = b"\x01vorbis" + struct.pack("<IBI", 0, 2, 44100) + bytes(14)
        data = page(2, 0, 0, ident) + page(4, 88200, 1, b"audio")
        info = parse_vorbis_stream(data)
        self.assertEqual((info.channels, info.sample_rate, info.final_granule, info.page_count),
                         (2, 44100, 88200, 2))
        self.assertIsNone(parse_vorbis_stream(data[:-1]))
        self.assertIsNone(parse_vorbis_stream(data + b"trailing"))

    def test_wave_pcm_and_optional_metadata(self):
        def chunk(tag, data):
            return tag + struct.pack("<I", len(data)) + data

        fmt = struct.pack("<HHIIHH", 1, 1, 44100, 88200, 2, 16)
        cue = struct.pack("<III4sIII", 1, 45, 2, b"data", 0, 0, 2)
        sampler = struct.pack("<15I", 0, 0, 22675, 60, 0, 0, 0, 1, 0, 45, 0, 0, 2, 0, 0)
        payload = b"WAVE" + chunk(b"fmt ", fmt) + chunk(b"cue ", cue) + chunk(b"smpl", sampler)
        payload += chunk(b"data", bytes(6))
        wave = parse_wave_pcm(b"RIFF" + struct.pack("<I", len(payload)) + payload)
        self.assertEqual((wave.channels, wave.sample_rate, wave.frame_count), (1, 44100, 3))
        self.assertEqual(parse_wave_cue_offsets(wave.metadata_chunks[b"cue "]), {45: 2})
        loop, = parse_wave_sampler(wave.metadata_chunks[b"smpl"]).loops
        self.assertEqual((loop.cue_id, loop.start_frame, loop.end_frame), (45, 0, 2))
        self.assertEqual(parse_wave_cue_offsets(bytes(52)), {})
        self.assertIsNone(parse_wave_sampler(sampler[:-1]))
