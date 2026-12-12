import unittest

from recap.story import chapter_check, choose_cutaways


class StoryTest(unittest.TestCase):
    def setUp(self):
        self.ids = [f"c001-s{i:03}" for i in range(1, 7)]
        self.chapter = {"scenes": [{"id": sid, "detail_score": 20+i}
                                   for i, sid in enumerate(self.ids)]}

    def test_out_of_order_or_foreign_ids_are_rejected(self):
        a, b, *_ = self.ids
        base = {"id": b, "line": "He opens the door.", "refs": [b]}
        for beats in ([base, {**base, "id": a, "refs": [a]}], [{**base, "refs": [b, "invented"]}]):
            with self.subTest(beats=beats), self.assertRaises(ValueError):
                chapter_check({"beats": beats, "memory": []}, self.chapter, set(self.ids), set(), 2)

    def test_a_cutaway_never_rewinds_into_previous_beat(self):
        a, b, c, d, e, f = self.ids
        spoken = "She turns the corner and catches sight of the tower for the first time."
        beats = [{"id": b, "refs": [b, c, f], "cutaway": c, "line": spoken},
                 {"id": e, "refs": [a, b, e, f], "cutaway": a, "line": spoken}]
        observations = {i: {"art": "Illustrated action"} for i in self.ids}
        choose_cutaways(beats, self.chapter, set(self.ids), observations)
        self.assertEqual([x["cutaway"] for x in beats], [c, f])


if __name__ == "__main__":
    unittest.main()
