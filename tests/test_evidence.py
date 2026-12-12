import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from recap.evidence import HEADER_HEIGHT, native_batches, native_board, observe, verify_scenes


def window(directory, name, width, height, color):
    path = f"{name}.png"
    Image.new("RGB", (width, height), color).save(directory / path)
    return dict(id=name, image=path, start=100, end=height - 100, context_start=0)


def decode(uri):
    return Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))


def row(scene_id):
    return dict(id=scene_id, kind="story", event="A person appears.", cue="Visible silhouette.",
                art="Figure", uncertain="")


class EvidenceTest(unittest.TestCase):
    def test_vertical_sheet_keeps_native_dimensions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            a = window(root, "c001-s001", 900, 1270, "#c00000")
            b = window(root, "c001-s002", 720, 1350, "#00b800")
            c = window(root, "c001-s003", 810, 2150, "#0000b0")
            d = window(root, "c001-s004", 810, 1250, "#0000b0")
            self.assertEqual(list(native_batches([a, b, c, d], root)), [[a, b], [c], [d]])
            with decode(native_board([a, b], root)) as sheet:
                self.assertEqual(sheet.size, (900, 1270 + 1350 + 2 * HEADER_HEIGHT))
                self.assertGreater(sheet.getpixel((400, HEADER_HEIGHT + 1268))[0], 160)
                second_image = 1270 + 2 * HEADER_HEIGHT
                # The second image is centered at x=90 with its original 720px width.
                self.assertLess(sheet.getpixel((40, second_image + 20))[1], 120)
                self.assertGreater(sheet.getpixel((94, second_image + 20))[1], 150)
                self.assertGreater(sheet.getpixel((805, second_image + 1348))[1], 150)

    def test_selected_fact_verification_and_legacy_reader(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scenes = [window(root, f"c001-s00{i}", 800, 1200, "white") for i in [1, 2, 3]]
            manifest = {"chapters": [{"name": "Episode 1", "scenes": scenes}]}

            class Client:
                requests = []

                def ask(self, stage, model, messages, check, **opts):
                    prompt, data = messages[0]["content"]
                    ids = [s["id"] for s in scenes if s["id"] in prompt["text"]]
                    with decode(data["image_url"]["url"]) as im:
                        self.requests.append((stage, ids, im.size, prompt["text"]))
                    result = {"items": [row(i) for i in ids]}
                    check(result)
                    return result

            client = Client()
            result = verify_scenes(client, manifest, root, [scenes[2]["id"], scenes[0]["id"]], 1)
            self.assertEqual(list(result), [scenes[0]["id"], scenes[2]["id"]])
            self.assertTrue(all(stage == "verify" and len(ids) == 1 and size == (800, 1200)
                                and "one character at a time" in prompt
                                for stage, ids, size, prompt in client.requests))
            with self.assertRaisesRegex(ValueError, "Unknown scene"):
                verify_scenes(client, manifest, root, ["c999-s001"], 1)
            self.assertEqual(len(client.requests), 2)
            self.assertEqual(verify_scenes(client, manifest, root, [], 1), {})

            client.requests.clear()
            observe(client, manifest, root, root, 1)
            self.assertEqual([r[2] for r in client.requests], [(800, 2492), (800, 1200)])

            scenes[1]["empty"] = True
            client.requests.clear()
            observed = observe(client, manifest, root, root, 1)
            self.assertEqual([r[1] for r in client.requests], [[scenes[0]["id"]], [scenes[2]["id"]]])
            self.assertEqual(observed[scenes[1]["id"]]["kind"], "empty")
            self.assertEqual(observed[scenes[1]["id"]]["event"], "")
            verify_scenes(client, manifest, root, [scenes[1]["id"]], 1)
            self.assertEqual(client.requests[-1][:2], ("verify", [scenes[1]["id"]]))

            with patch("recap.evidence.read_batch", return_value=[row(s["id"]) for s in scenes]) as old:
                observe(client, manifest, root, root, 1, native=False)
                old.assert_called_once_with(client, "Episode 1", scenes, root)

    def test_board_metadata_as_art_triggers_two_byte_exact_originals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            scenes = [window(root, f"c001-s00{i}", 805, 800, "white") for i in (1, 2)]
            posted = []

            class Client:
                def ask(self, stage, model, messages, check, **opts):
                    prompt, data = messages[0]["content"]
                    ids = [s["id"] for s in scenes if s["id"] in prompt["text"]]
                    posted.append(base64.b64decode(data["image_url"]["url"].split(",", 1)[1]))
                    items = [row(sid) for sid in ids]
                    if len(ids) > 1:
                        items[0].update(kind="paratext", event="Yellow header identifies the artwork",
                                        cue="Yellow bar contains label c001-s001", art="Not visible")
                    check({"items": items})
                    return {"items": items}

            m = {"chapters": [{"name": "Episode 1", "scenes": scenes}]}
            obs = observe(Client(), m, root, root, workers=1)
            self.assertEqual([r["kind"] for r in obs.values()], ["story", "story"])
            self.assertEqual(posted[1:], [(root/s["image"]).read_bytes() for s in scenes])


if __name__ == "__main__":
    unittest.main()
