"""Audio assets must play promptly and work with basic WAV decoders."""

import re
import sys
import unittest
import wave
from array import array
from pathlib import Path

COMPONENT = Path(__file__).parents[1] / "custom_components/p2p_eew"
SOUNDS = COMPONENT / "sounds"


class SoundFilesTests(unittest.TestCase):
    def test_blueprint_lists_all_real_cues_twice(self):
        blueprint = (COMPONENT / "blueprints/eew_alarm.yaml").read_text(
            encoding="utf-8"
        )
        choices = re.findall(r"^ +value: (\w+\.wav)$", blueprint, re.MULTILINE)
        real = {p.name for p in SOUNDS.glob("*.wav")} - {"test.wav"}
        self.assertEqual(len(real), 7)
        self.assertCountEqual(choices, [*real, *real])
        self.assertIn("media-source://p2p_eew/test.wav", blueprint)

    def test_wav_format_onset_and_headroom(self):
        self.assertEqual(len(list(SOUNDS.glob("*.wav"))), 8)
        for path in SOUNDS.glob("*.wav"):
            with self.subTest(sound=path.name), wave.open(str(path), "rb") as audio:
                self.assertEqual(audio.getparams()[:3], (1, 2, 44100))
                self.assertEqual(audio.getcomptype(), "NONE")
                pcm = array("h", audio.readframes(audio.getnframes()))
                if sys.byteorder == "big":
                    pcm.byteswap()
                self.assertEqual(len(pcm), audio.getnframes())
                self.assertTrue(44100 < len(pcm) < 6 * 44100)
                self.assertGreater(max(map(abs, pcm[:4410])), 1000)
                self.assertLess(max(map(abs, pcm)), 30000)
                self.assertLess(max(map(abs, pcm[-441:])), 100)
