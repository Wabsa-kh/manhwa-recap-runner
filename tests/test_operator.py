import json
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from PIL import Image

from recap.continuity import carry_threads
from recap.desktop import Queue
from recap.presentation import release_messages
from recap.render import render


class OperatorTests(unittest.TestCase):
    def test_folder_intake_uses_series_worker_and_persists_project_settings(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            chapter = root/"original"/"Chapter 1"
            chapter.mkdir(parents=True)
            Image.new("RGB",(64,64),"white").save(chapter/"01.png")
            queue = Queue(root/"queue")
            queue.add({"mode":"folder","source":str(chapter.parent),"part_min":45,"part_max":60,
                       "narrate":False,"release_mode":"full_only","editorial":{"include_cta":False}})
            job, = queue.jobs
            self.assertEqual(job["last"],1)
            self.assertIn("series",queue.command(job))
            config = tomllib.loads((queue.root/job["id"]/"recap.toml").read_text(encoding="utf-8"))
            self.assertEqual(config["video"]["height"],1080)
            self.assertEqual(config["video"]["part_max"],60)
            self.assertEqual(config["video"]["release_mode"],"full_only")
            self.assertFalse(json.loads(config["video"]["editorial_json"])["include_cta"])
            queue.queue_hold(True)
            queue.change(job["id"],"pause")
            queue.change(job["id"],"archive")
            reopened = Queue(queue.root)
            self.assertTrue(reopened.summary()["paused"])
            self.assertTrue(reopened.project(job["id"])["archived"])
            reopened.change(job["id"],"restore")
            self.assertFalse(reopened.project(job["id"])["archived"])

    def test_continuity_changes_only_resolve_the_cited_thread(self):
        a = {"id":"c001-s002","question":"What did she see in the cave?","refs":["c001-s002"]}
        b = {"id":"c002-s001","question":"Where did the other guide go?","refs":["c002-s001"]}
        self.assertEqual(carry_threads([a],[b],[]),[a,b])
        self.assertEqual(carry_threads([a,b],[],["c001-s002"]),[b])
        intro,outro,subscribe = release_messages({"ending":"next","previous_release_line":"She went inside.",
            "editorial":{"intro":"Welcome back.","include_cta":False}})
        self.assertIn("She went inside.",intro)
        self.assertIn("Thanks for watching",outro)
        self.assertFalse(subscribe)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_1080p_edit_publishes_real_runtime(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            scenes, beats = [], []
            for i,color in enumerate(("navy","orange"),1):
                image = f"{i}.png"
                scene_id = f"c001-s00{i}"
                Image.new("RGB",(160,130),color).save(root/image)
                scenes.append({"id":scene_id,"image":image,"source_files":[image]})
                beats.append({"id":scene_id,"line":f"Scene {i}.","seconds":1.1,"transition":"dissolve"})
            cut = {"height":1080,"direction":"balanced","beats":beats}
            dest = root/"out"
            video = render({"chapters":[{"name":"Chapter","scenes":scenes}]},root,cut,dest)
            result = subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-show_entries",
                                              "stream=width,height","-of","json",video])
            self.assertEqual(json.loads(result)["streams"],[{"width":1920,"height":1080}])
            self.assertEqual(json.loads((dest/"render-timing.json").read_text(encoding="utf8"))["height"],1080)
