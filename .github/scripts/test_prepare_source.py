"""Offline checks for both supported GitHub worker input layouts."""

import io
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

import prepare_source as inputs


def tiny_strip():
    image = Image.new("RGB", (32, 64), "teal")
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


class SourceTests(unittest.TestCase):
    def test_wrapped_series_archive_to_workflow_output(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            archive = work / "fixture.zip"
            png = tiny_strip()
            with zipfile.ZipFile(archive, "w") as source:
                for chapter in ("Episode 1", "Episode 2"):
                    source.writestr(f"My Series/{chapter}/001.png", png)
                source.writestr("My Series/cover.png", png)
                source.writestr("My Series/.metadata.json", "{}")
                source.writestr("My Series/notes.txt", "not a source file")
            env = {"RUNNER_TEMP": temp, "GITHUB_OUTPUT": str(work / "output"), "RECAP_SOURCE_URL": "https://example.invalid/test"}
            with patch.dict(os.environ, env), patch("sys.argv", ["prepare_source.py", "--mode", "archive"]):
                with patch.object(inputs, "download_zip", side_effect=lambda url, path: shutil.copyfile(archive, path)):
                    inputs.main()
            folder = Path((work / "output").read_text().strip().removeprefix("folder="))
            self.assertEqual(folder, work / "recap-source" / "My Series")
            self.assertEqual((folder / "Episode 2/001.png").read_bytes(), png)
            self.assertTrue((folder / ".metadata.json").exists())
            self.assertFalse((folder / "notes.txt").exists())

    def test_repository_input_single_chapter(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            series = workspace / "data" / "My Series"
            episode = series / "Episode 1"
            episode.mkdir(parents=True)
            (episode / "001.png").write_bytes(tiny_strip())
            env = {"GITHUB_WORKSPACE": temp, "GITHUB_OUTPUT": str(workspace / "output")}
            argv = ["prepare_source.py", "--mode", "checkout", "--subfolder", "My Series"]
            with patch.dict(os.environ, env), patch("sys.argv", argv):
                inputs.main()
            folder = (workspace / "output").read_text().strip().removeprefix("folder=")
            self.assertEqual(Path(folder), series.resolve())
            self.assertEqual(inputs.series_folder(workspace / "data", ""), series.resolve())

    def test_reject_invalid_paths_before_extracting(self):
        for name in ["../outside", "/folder", "bad\nname", "C:/folder", "folder\\file"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                inputs.relative_parts(name)

    def test_pdf_only_wrapper_is_unwrapped(self):
        with TemporaryDirectory() as temp:
            wrapper = Path(temp)
            series = wrapper / "PDF series"
            series.mkdir()
            Image.new("RGB", (32, 32)).save(series / "Episode 1.pdf")
            self.assertEqual(inputs.series_folder(wrapper, ""), series.resolve())

    def test_duplicate_inputs_rejected_before_extraction(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            with zipfile.ZipFile(base / "source.zip", "w") as source:
                source.writestr("Episode 1/panel.png", tiny_strip())
                source.writestr("Episode 1/PANEL.png", tiny_strip())
            with self.assertRaisesRegex(ValueError, "duplicate"):
                inputs.extract_zip(base / "source.zip", base / "source")
            self.assertFalse((base / "source").exists())

    def test_download_errors_do_not_expose_source_url(self):
        opener = unittest.mock.Mock()
        opener.open.side_effect = ValueError("signed-value-that-should-stay-private")
        with patch.object(inputs, "build_opener", return_value=opener):
            with self.assertRaises(ValueError) as caught:
                inputs.download_zip("https://example.invalid/media?credential=private", Path("unused"))
        self.assertEqual(str(caught.exception), "Source download failed. Check connectivity and the signed URL.")


if __name__ == "__main__":
    unittest.main()
