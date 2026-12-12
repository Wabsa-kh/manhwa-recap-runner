import csv
import json
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw

from recap.render import FPS, _art_regions, _beat_pictures, _contact_sheet, render
from recap.pictures import prepare_pictures
from recap.scroll import write_scroll


class RenderTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_long_visual_review_checks_every_shot_across_page_break(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "many-shots.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=96x64:rate=24", "-frames:v", "244",
                            "-c:v", "libx264", "-threads", "1", str(source)], check=True)
            shots = [{"start":i*4,"frames":4,"chapter":"Chapter 1","id":str(i)} for i in range(61)]
            _contact_sheet(source, shots, root/"contact-sheet.jpg", "Review")
            self.assertTrue((root/"contact-sheet.jpg").is_file())
            self.assertTrue((root/"contact-sheet-002.jpg").is_file())

    def test_whole_panel_crosses_both_evidence_and_download_seams(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            im = Image.new("RGB", (240, 870), "white")
            draw = ImageDraw.Draw(im)
            draw.text((60, 28), "A moment later...", fill="black")
            draw.rectangle((18, 212, 221, 763), fill="#355268", outline="#161827", width=3)
            for y in range(230, 749, 14):
                draw.line((29, y, 205, y+9), fill="#e7a671", width=4)
            class Source:
                width, height = im.size
                def crop(self, a, b):
                    return im.crop((0,a,self.width,b)), []
            write_scroll(Source(), root/"episode.tif")
            scenes = [{"id":f"s{i}", "start":a, "end":b, "context_start":a, "focus_y":(b-a)//2}
                      for i,(a,b) in enumerate([(0,180),(180,460),(460,820)])]
            chapter = {"index":1,"digest":"fixture","name":"Episode 1","width":im.width,
                       "height":im.height,"scroll":"episode.tif","scenes":scenes,
                       "strips":[{"name":"001.png","start":0,"end":500},
                                 {"name":"002.png","start":500,"end":870}]}
            manifest = {"chapters":[chapter]}
            prepare_pictures(manifest,root)
            self.assertFalse(scenes[0]["picture_ok"])
            self.assertTrue(scenes[1]["picture_ok"])
            top,bottom = scenes[1]["picture_span"]
            self.assertLessEqual(top, 212)
            self.assertGreaterEqual(bottom, 764)
            self.assertEqual(scenes[1]["picture_key"], scenes[2]["picture_key"])
            self.assertEqual(scenes[2]["picture_sources"], ["001.png","002.png"])
            first = root/scenes[1]["picture_path"]
            before = first.stat().st_mtime_ns
            manifest["picture_kinds"] = {"s2":"paratext"}
            prepare_pictures(manifest,root)
            self.assertEqual(first.stat().st_mtime_ns, before)
            self.assertFalse(scenes[2]["picture_ok"])

    def test_gutters_separate_panel_art(self):
        page = Image.new("RGB", (320, 680), "white")
        ink = ImageDraw.Draw(page)
        ink.rectangle((30, 50, 290, 240), fill="navy")
        ink.rectangle((30, 350, 290, 610), fill="orange")
        regions = _art_regions(page, 450)
        self.assertEqual(len(regions), 2)
        for _, _, im in regions:
            self.assertLess(im.height, 300)
            self.assertLess(im.width, page.width)

    def test_cutaway_respects_visual_evidence_and_reading_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            im = Image.new("RGB", (260, 240), "#472440")
            draw = ImageDraw.Draw(im)
            for x in range(16, 210, 11):
                draw.line((x, 12, x+34, 205), fill="#f2d89f", width=5)
            im.save(root/"art.png")
            Image.new("RGB", im.size, "#343240").save(root/"blank.png")
            chapter = {"name":"Example"}
            one = {"id":"a", "image":"art.png"}
            two = {"id":"b", "image":"art.png"}
            blank = {"id":"c", "image":"blank.png"}
            sources = {s["id"]:(chapter,s) for s in (one,two,blank)}
            order = {"a":0,"b":1,"c":2}
            beat = {"id":"b", "cutaway":"a"}
            def selected(frames, kinds):
                rows = _beat_pictures(beat, frames, sources, order, root, kinds)
                return [scene["id"] for scene, _ in rows]
            self.assertEqual(selected(FPS*7, {}), ["a","b"])
            self.assertEqual(selected(FPS*5, {}), ["b"])
            self.assertEqual(selected(FPS*7, {"a":"paratext"}), ["b"])
            beat["cutaway"] = "c"
            self.assertEqual(selected(FPS*7, {}), ["b"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_every_timeline_frame_and_asset_survives_portable_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenes = []
            for i, color in enumerate(["navy", "orange"]):
                im = Image.new("RGB", (220, 160), "ivory")
                ImageDraw.Draw(im).rectangle((20, 15, 200, 145), fill=color)
                name = f"part {i}.png"
                im.save(root / name)
                scenes.append({"id":f"c001-s00{i+1}", "image":name, "source_files":[name]})
            manifest = {"title":"Comic", "chapters":[{"name":"Episode 1","scenes":scenes}]}
            beats = [{"id":s["id"], "line":f"Scene {i}.", "seconds":.375}
                     for i, s in enumerate(scenes)]
            out = root / "before move"
            render(manifest, root, {"beats":beats}, out)
            portable = out.rename(root/"another place")
            mlt = ET.parse(portable/"recap.mlt")
            for asset in mlt.findall(".//producer/property[@name='resource']"):
                if asset.text != "0":
                    self.assertFalse(Path(asset.text).is_absolute())
                    self.assertTrue((portable / asset.text).is_file())
            markers = mlt.findall(".//properties[@name='shotcut:markers']/properties")
            self.assertEqual(len(markers), 2)
            self.assertIn("Scene 1.", markers[1].find("property[@name='text']").text)
            with (portable/"voiceover.csv").open(encoding="utf-8-sig", newline="") as cues:
                rows = list(csv.DictReader(cues))
            self.assertEqual(rows[-1]["End (exclusive)"], "00:00:00.750")
            probe = subprocess.check_output(["ffprobe","-v","error","-show_streams",
                                            "-of","json",str(portable/"recap.mp4")])
            streams = json.loads(probe)["streams"]
            self.assertEqual([s["codec_type"] for s in streams], ["video"])
            self.assertEqual(int(streams[0]["nb_frames"]), round(.75*FPS))
            self.assertTrue((portable/"contact-sheet.jpg").stat().st_size > 500)
            self.assertIn("part 1.png", (portable/"media-credits.txt").read_text(encoding="utf-8"))
            with self.assertRaisesRegex(ValueError, "chapter and scene order"):
                render(manifest, root, {"beats":list(reversed(beats))}, portable)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_cues_keep_whole_spoken_beats_across_seams_and_new_chapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chapters, beats = [], []
            for episode in (1, 2):
                scenes = []
                for page in (1, 2):
                    sid = f"c00{episode}-s00{page}"
                    im = Image.new("RGB", (200, 240), "#46304f" if page == 1 else "#334855")
                    draw = ImageDraw.Draw(im)
                    for x in range(0, 165, 11):
                        draw.line((x, 14, x+31, 220), fill="#f2d89f", width=5)
                    im.save(root/f"{sid}.png")
                    scenes.append({"id":sid, "image":f"{sid}.png",
                                   "source_files":[f"{page}.png",f"{page+1}.png"]})
                chapters.append({"name":f"Episode {episode}", "scenes":scenes})
                beats.append({"id":scenes[1]["id"], "cutaway":scenes[0]["id"],
                              "line":'Hyeonu pauses, then asks “Again?”', "seconds":5.75})
            out = root/"video"
            render({"title":"Tower", "chapters":chapters}, root, {"beats":beats}, out)
            with (out/"voiceover.csv").open(encoding="utf-8-sig", newline="") as stream:
                cues = list(csv.DictReader(stream))
            self.assertEqual(len(cues), 2)
            self.assertEqual(cues[0]["Voice-over"], beats[0]["line"])
            self.assertEqual(cues[0]["End (exclusive)"], cues[1]["Start"])
            self.assertEqual(cues[1]["End (exclusive)"], "00:00:11.500")
            self.assertEqual(cues[1]["Evidence ID"], "c002-s002")
            self.assertEqual(cues[1]["Pictures in reading order"], "c002-s001 + c002-s002")
            tree = ET.parse(out/"recap.mlt")
            entries = tree.findall(".//playlist[@id='artwork']/entry")
            frames = sum(int(e.get("out"))-int(e.get("in"))+1 for e in entries)
            self.assertEqual((len(entries), frames), (4, round(11.5*FPS)))
            markers = tree.findall(".//properties[@name='shotcut:markers']/properties")
            self.assertEqual(len(markers), 2)
            credits = (out/"media-credits.txt").read_text(encoding="utf-8").splitlines()
            companion = next(line for line in credits if "c002-s001 + c002-s002" in line)
            self.assertIn("1.png, 2.png, 3.png", companion)
            self.assertEqual(companion.count("2.png"), 1)
