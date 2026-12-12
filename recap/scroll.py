"""A single lossless, seekable chapter master with bounded working memory."""
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
import zlib

import numpy as np
import tifffile
from PIL import Image


ROWS = 512


def write_scroll(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)

    def strips():
        for top in range(0, source.height, ROWS):
            pixels, _ = source.crop(top, min(top + ROWS, source.height))
            yield zlib.compress(pixels.tobytes(), level=3)

    with NamedTemporaryFile(dir=target.parent, suffix=".tif", delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        with tifffile.TiffWriter(temp, bigtiff=source.height*source.width*3 >= 2**32-2**25) as tif:
            tif.write(strips(), shape=(source.height, source.width, 3), dtype=np.uint8,
                      photometric="rgb", rowsperstrip=ROWS, compression="deflate", metadata=None)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


class Scroll:
    def __init__(self, path):
        self.tif = tifffile.TiffFile(path)
        self.page = self.tif.pages[0]
        self.width, self.height = self.page.imagewidth, self.page.imagelength
        self._cached = lru_cache(maxsize=6)(self._read)

    def _read(self, block):
        handle = self.tif.filehandle
        handle.seek(self.page.dataoffsets[block])
        rgb = zlib.decompress(handle.read(self.page.databytecounts[block]))
        return np.frombuffer(rgb, np.uint8).reshape(-1, self.width, 3)

    def crop(self, start, end):
        if not 0 <= start < end <= self.height:
            raise ValueError("Crop outside the chapter scroll")
        rows = self.page.rowsperstrip
        pixels = np.empty((end-start, self.width, 3), dtype=np.uint8)
        for block in range(start // rows, (end-1) // rows + 1):
            origin = block * rows
            lo, hi = max(start, origin), min(end, origin+rows)
            pixels[lo-start:hi-start] = self._cached(block)[lo-origin:hi-origin]
        return Image.fromarray(pixels)

    def close(self):
        self._cached.cache_clear()
        self.tif.close()
