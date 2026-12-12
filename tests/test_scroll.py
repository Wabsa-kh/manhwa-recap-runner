import tempfile
import unittest
from pathlib import Path

import numpy as np
import tifffile
from PIL import Image

from recap.ingest import ingest
from recap.scroll import Scroll


class ScrollTest(unittest.TestCase):
    def test_native_wide_master_spans_input_seams_and_tiff_strips(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source" / "Episode 1"
            source.mkdir(parents=True)
            width, height = 1313, 1121
            pixels = np.random.default_rng(19).integers(0, 256, (height, width, 3), dtype=np.uint8)
            for name, lo, hi in [("1", 0, 423), ("2", 423, 1004), ("10", 1004, height)]:
                Image.fromarray(pixels[lo:hi]).save(source / f"{name}.png")
            output = Path(temp) / "out"
            chapter = ingest(source.parent, output)["chapters"][0]
            self.assertEqual((chapter["width"], chapter["height"]), (width, height))
            master = output / chapter["scroll"]
            # An independent TIFF decoder checks every output pixel, including both input seams.
            np.testing.assert_array_equal(tifffile.imread(master), pixels)
            scroll = Scroll(master)
            try:
                # This sample crosses both source seams and two storage-strip boundaries.
                np.testing.assert_array_equal(np.asarray(scroll.crop(411, 1037)), pixels[411:1037])
            finally:
                scroll.close()
            with Image.open(output / chapter["scenes"][0]["image"]) as evidence:
                self.assertEqual(evidence.width, width)


if __name__ == "__main__":
    unittest.main()
