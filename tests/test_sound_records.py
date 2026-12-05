import struct
import unittest

from ddo_offline.sound_records import parse_sound_record, sound_cue_media_did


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
