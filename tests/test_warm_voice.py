from types import SimpleNamespace
import unittest

from recap.warm_voice import LEAD_IN, opening_time


class WarmVoiceTest(unittest.TestCase):
    def test_removes_lead_in_at_verified_transcript_boundary(self):
        line = "The man waited outside."
        tokens = LEAD_IN.split() + line.split()
        words = [SimpleNamespace(word=token, start=i*.3, end=i*.3+.22)
                 for i, token in enumerate(tokens)]
        cut = opening_time(line, words)
        self.assertGreater(cut, words[len(LEAD_IN.split())-1].end)
        self.assertLessEqual(cut, words[len(LEAD_IN.split())].start)

    def test_never_exports_an_unverified_lead_in(self):
        words = [SimpleNamespace(word="changed", start=3, end=4)]
        with self.assertRaises(ValueError):
            opening_time("The man waited outside.", words)

    def test_recognizer_can_merge_the_last_two_lead_in_words(self):
        line = "Monsters started showing up."
        prefix = LEAD_IN.split()[:-2] + ["interview"]
        words = [SimpleNamespace(word=token, start=i*.3, end=i*.3+.22)
                 for i, token in enumerate(prefix + line.split())]
        self.assertGreater(opening_time(line, words), words[len(prefix)-1].end)
