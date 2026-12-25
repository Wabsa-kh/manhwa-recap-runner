import base64
import csv
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np
from PIL import Image

from recap.render import render
from recap.tts import RATE


class NarratedRenderTest(unittest.TestCase):
    def test_uses_measured_audio_and_renders_three_cited_panels(self):
        sample = io.BytesIO()
        with wave.open(sample, "wb") as voice:
            voice.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            tone = np.sin(np.arange(RATE*3)*.05)*3000
            voice.writeframes(tone.astype("<i2").tobytes())
        response = {"status": "completed", "steps": [{"type": "model_output", "content": [
            {"type": "audio", "data": base64.b64encode(sample.getvalue()).decode()}]}]}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            scenes = []
            for sid, color in zip(("a", "b", "c"), ("red", "green", "blue")):
                Image.new("RGB", (130, 160), color).save(root / f"{sid}.png")
                scenes.append({"id": sid, "image": f"{sid}.png", "picture_ok": True, "picture_key": sid})
            manifest = {"chapters": [{"name": "Chapter 1", "scenes": scenes}]}
            story = {"beats": [{"id": "b", "panels": ["a", "b", "c"], "line": "She finally understood."}]}
            with patch.dict("os.environ", {"GEMINI_API_KEY": "test-placeholder"}), patch(
                "recap.google.requests.post") as post:
                post.return_value.ok = True
                post.return_value.json.return_value = response
                movie = render(manifest, root, story, root/"video", narrated=True)
                self.assertEqual(post.call_args.kwargs["json"]["model"], "gemini-3.8-flash-tts")
                self.assertEqual(post.call_args.kwargs["json"]["input"][0]["content"][0]["text"],
                                 "She finally understood.")
                self.assertEqual(post.call_count, 1)
            streams = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(movie)
            ]))["streams"]
            self.assertEqual({s["codec_type"] for s in streams}, {"video", "audio"})
            self.assertAlmostEqual(float(streams[0]["duration"]), float(streams[1]["duration"]), places=2)
            self.assertGreater(float(streams[0]["duration"]), 3)
            with (root/"video/voiceover.csv").open(encoding="utf-8-sig") as file:
                self.assertEqual(next(csv.DictReader(file))["Pictures in reading order"], "a + b + c")
            self.assertIn("narration.wav", (root/"video/recap.mlt").read_text(encoding="utf-8"))
