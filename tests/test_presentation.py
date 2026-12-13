import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from recap.connections import drive_config
from recap.library import join
from recap.presentation import ending_line
from recap.render import FPS, _encode, _ending
from recap.transitions import PRESETS, select


class PresentationTest(unittest.TestCase):
    def test_movement_is_held_for_first_or_short_shot(self):
        shot = {"frames":40,"chapter":"2","starts_beat":True,"motion":"scroll"}
        prev = {"frames":40,"chapter":"1"}
        self.assertEqual(select(shot, None, "glide-left", FPS), PRESETS["cut"])
        self.assertEqual(select(shot, prev, "auto", FPS), PRESETS["dissolve"])
        self.assertEqual(select(shot, prev, "wipe-left", FPS), PRESETS["wipe-left"])
        self.assertEqual(select({**shot, "frames":4}, prev, "dissolve", FPS), PRESETS["cut"])

    def test_config_requires_private_drive_and_preserves_custom_message(self):
        self.assertEqual(drive_config("[disk]\n" "type = drive\n" "[manhwa]\n"
                                     "type = crypt\nremote = disk:Manhwa Studio\npassword = abc\n"),["manhwa:"])
        with self.assertRaisesRegex(ValueError,"encrypted"):
            drive_config("[disk]\ntype = drive\n")
        message = "Thank you for watching with me today. Subscribe for more stories like this one."
        self.assertEqual(ending_line("final", "   "+message.replace("you ", "you    ")), message)
        with self.assertRaises(ValueError):
            ending_line("next", "Bye")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_transition_presets_and_separate_outro_decode(self):
        with tempfile.TemporaryDirectory() as folder, patch("recap.render.WIDTH",192), patch("recap.render.HEIGHT",108):
            path = Path(folder)
            Image.new("RGB",(192,108),"darkblue").save(path/"previous.png")
            Image.new("RGB",(192,108),"darkorange").save(path/"shot.jpg")
            for key,incoming in PRESETS.items():
                with self.subTest(key=key):
                    clip = path/(key+".mp4")
                    _encode({"plate":"shot.jpg","frames":24},clip,path,incoming if incoming[0] else None)
                    count = subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0",
                                                    "-show_entries","stream=nb_frames","-of","csv=p=0",clip])
                    self.assertEqual(int(count), 24)
            _ending(path,"shot.jpg",ending_line("final"),200,None)
            join([path/"cut.mp4",path/"ending.mp4"],path/"packaged.mp4")
            subprocess.run(["ffmpeg","-v","error","-xerror","-i",path/"packaged.mp4","-f","null","-"],check=True)
