import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from recap.jobs import _public_id, run_series
from recap.nim import save_json
from recap.sources import SourceChapter


class SeriesJobTest(unittest.TestCase):
    def test_mirror_identity_survives_runner_folder_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second = (Path(folder) / f"runner-{n}.png" for n in range(2))
            for image in (first, second):
                image.write_bytes(b"same source page")
            left, right = (SourceChapter(1, "Chapter 1", p.as_uri(), (p,)) for p in (first, second))
            self.assertEqual(_public_id(left), _public_id(right))
            second.write_bytes(b"changed source page")
            self.assertNotEqual(_public_id(left), _public_id(right))

    def test_index_session_completion_cross_volume_handoff_and_noop(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = root / "recap.toml"
            cfg.write_text('links=["https://example.com/book"]\n[session]\nmax_chapters=2\n'
                           '[video]\nmax_chapters=3\ntarget_minutes=1\nwords_per_chapter=75\n'
                           'wpm=230\neditor_notes="notes.json"\n')
            save_json(root/"notes.json", [{"note": "A confirmed fact", "refs": ["c001-s001", "c004-s001"]}])
            chapters = [SourceChapter(i, f"Episode {i}", f"https://example.com/{i}") for i in range(1, 5)]
            calls, fetched = [], []

            def fetch(options, cache, selected):
                fetched.append([c.ordinal for c in selected])
                view = root/"src"
                for c in selected:
                    chapter = view/f"{c.ordinal:05d} - {c.name}"
                    chapter.mkdir(parents=True, exist_ok=True)
                    (chapter/"001.png").touch()
                return view

            def execute(args, check):
                calls.append(args)
                self.assertTrue(check)
                folder = Path(args[args.index("--out")+1])
                folder.mkdir(parents=True, exist_ok=True)
                if "--read-only" in args:
                    return
                (folder / "video").mkdir()
                (folder / "video/recap.mp4").write_bytes(b"fixture")
                save_json(folder/"story.json", {"beats": [{"line": "A short test line."}]})
                save_json(folder/"outline.json", {})
                save_json(folder/"continuity.json", [])
                save_json(folder/"series-state.json", {"confirmed": ["the doctor has arrived"]})
                refs = json.loads(Path(args[args.index("--editor-notes")+1]).read_text())[0]["refs"]
                self.assertEqual(len(refs), 1)
                if "--previous-video" in args:
                    prior = Path(args[args.index("--previous-video")+1])
                    self.assertEqual(json.loads((prior/"series-state.json").read_text())["confirmed"],
                                     ["the doctor has arrived"])

            with patch("recap.sources.list_chapters", return_value=chapters), \
                 patch("recap.sources.fetch_selected", side_effect=fetch), \
                 patch("recap.jobs.subprocess.run", side_effect=execute):
                self.assertEqual(run_series(cfg, plan_only=True)[0]["status"], "indexing")
                self.assertEqual(fetched, [])
                stage = run_series(cfg)
                self.assertEqual(stage[0]["new_chapters"], [1, 2])
                self.assertIn("--read-only", calls[0])
                finish = run_series(cfg)
                self.assertEqual([v["status"] for v in finish], ["completed", "completed"])
                self.assertEqual(fetched, [[1, 2], [1, 2, 3], [4]])
                self.assertEqual(calls[-1][calls[-1].index("--chapter-offset")+1], "3")
                self.assertIn("--previous-video", calls[-1])
                self.assertEqual(finish[-1]["words"], 4)
                self.assertEqual(run_series(cfg), [])
                self.assertEqual(len(calls), 3)

    def test_failure_does_not_mark_video_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cfg = root / "recap.toml"
            cfg.write_text('links=["https://example.com/book"]')
            catalog = [SourceChapter(1, "Episode 1", "https://example.com/1")]
            with patch("recap.sources.list_chapters", return_value=catalog), \
                 patch("recap.sources.fetch_selected", return_value=root), \
                 patch("recap.jobs.subprocess.run", side_effect=RuntimeError("simulated outage")):
                with self.assertRaises(RuntimeError):
                    run_series(cfg)
                plan = run_series(cfg, plan_only=True)
                self.assertEqual(plan[0]["new_chapters"], [1])
                self.assertFalse(list(root.rglob("volumes.json")))
