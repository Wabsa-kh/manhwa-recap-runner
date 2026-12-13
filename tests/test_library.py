import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from recap.jobs import load_config
from recap.library import assemble


class LibraryTest(unittest.TestCase):
    def test_ordered_join_and_unchanged_resume(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            config = root/"test.toml"
            config.write_text('links=["https://example.org/book"]\noutput="output"\n', encoding="utf-8")
            out, _, _, _, jobs = load_config(config)
            key = jobs[0]["id"]
            rows = []
            for n, color in [(1, "red"), (2, "blue")]:
                name = f"chapters-{n:04d}-{n:04d}"
                d = out/"videos"/key/name
                (d/"video").mkdir(parents=True)
                (d/"script.md").write_text(str(n), encoding="utf-8")
                subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                                f"color={color}:size=32x32:rate=24:duration=0.5", "-c:v", "libx264",
                                str(d/"video/recap.mp4")], check=True)
                rows.append(dict(volume=name, chapters=[dict(ordinal=n)]))
            checkpoint = out/"checkpoint"/key
            checkpoint.mkdir(parents=True)
            (checkpoint/"volumes.json").write_text(json.dumps(rows[::-1]), encoding="utf-8")
            movie, = assemble(config)
            frames = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                              "stream=nb_frames", "-of", "csv=p=0", str(movie)])
            self.assertEqual(int(frames), 24)
            self.assertEqual((movie.parent/"script.md").read_text(), "1\n\n2")
            original = movie.stat().st_mtime_ns
            self.assertEqual(assemble(config)[0].stat().st_mtime_ns, original)
            for row in rows:
                d = out/"videos"/key/row["volume"]/"video"
                (d/"ending.mp4").write_bytes((d/"recap.mp4").read_bytes())
                row["catalog_end"] = 2
            (checkpoint/"volumes.json").write_text(json.dumps(rows), encoding="utf-8")
            movie, = assemble(config)
            frames = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                              "stream=nb_frames", "-of", "csv=p=0", str(movie)])
            self.assertEqual(int(frames), 36)
