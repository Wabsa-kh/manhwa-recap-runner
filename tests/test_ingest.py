import io
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from recap.ingest import ingest


class IngestTest(unittest.TestCase):
    def test_reconstructs_across_file_seams_with_overlap_and_stable_ids(self):
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch) / "comic"
            episode = source / "Episode 2"
            episode.mkdir(parents=True)
            pixels = np.random.default_rng(7).integers(0, 256, (804, 160, 3), dtype=np.uint8)
            pixels[210:244] = 255
            pixels[473:525] = 0
            expected = Image.fromarray(pixels)
            # Deliberately unpadded names and seams that do not match panel boundaries.
            for name, start, end in [("1", 0, 90), ("2", 90, 319), ("10", 319, 804)]:
                expected.crop((0, start, 160, end)).save(episode / f"{name}.png")
            (source / "Episode 2.pdf").write_bytes(b"unused duplicate PDF")
            second = source / "Episode 10"
            second.mkdir()
            expected.crop((0, 0, 160, 120)).save(second / "1.png")
            output = Path(scratch) / "work"
            manifest = ingest(source, output)
            chapters = manifest["chapters"]
            self.assertEqual([c["name"] for c in chapters], ["Episode 2", "Episode 10"])
            self.assertEqual(chapters[0]["strip_count"], 3)
            scenes = chapters[0]["scenes"]
            self.assertTrue(all(s["cut"] == "gutter" for s in scenes[:-1]))
            self.assertEqual(scenes[0]["start"], 0)
            self.assertEqual(scenes[-1]["end"], 804)
            for left, right in zip(scenes, scenes[1:]):
                self.assertEqual(left["end"], right["start"])
                self.assertGreater(left["context_end"], right["context_start"])
            for s in scenes:
                a, b = s["context_start"], s["context_end"]
                crop = expected.crop((0, a, 160, b))
                reference = io.BytesIO()
                crop.save(reference, "JPEG", quality=92, subsampling=0, optimize=False)
                # Byte-exact reconstruction proves seams and padding preserve pixels.
                self.assertEqual((output / s["image"]).read_bytes(), reference.getvalue())
                self.assertTrue(0 <= s["focus_y"] < b-a)
            selected = ingest(source, output, chapters=[2])
            self.assertEqual(selected["chapters"], [chapters[1]])
            self.assertEqual(selected["chapters"][0]["scenes"][0]["id"], "c002-s001")
            self.assertEqual(selected, json.loads((output / "manifest.json").read_text()))

    def test_pdf_only_rendering_and_flag_for_blank_page(self):
        try:
            import pypdfium2  # noqa: F401
        except ImportError:
            self.skipTest("PDF extra is not installed")
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch) / "Episode 2.pdf"
            Image.new("RGB", (100, 70), "white").save(source, "PDF", save_all=True,
                        append_images=[Image.new("RGB", (100, 80), "white")])
            result = ingest(source, Path(scratch) / "out")["chapters"][0]
            self.assertEqual(result["strip_count"], 2)
            self.assertEqual(result["width"], 800)
            self.assertEqual(result["height"], 1200)
            self.assertTrue(all(s["empty"] for s in result["scenes"]))
            self.assertEqual(result["scenes"][0]["source_files"],
                             ["Episode 2.pdf#page=1", "Episode 2.pdf#page=2"])


if __name__ == "__main__":
    unittest.main()
