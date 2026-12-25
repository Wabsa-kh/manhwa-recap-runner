import argparse
import json
import os
import sys
import subprocess
import tomllib
import time
from pathlib import Path

from .evidence import observe, verify_scenes
from .ingest import ingest
from .google import Gemini
from .nim import TemporaryServiceLimit, save_json


def metadata(source):
    root = source if source.is_dir() else source.parent
    path = root / ".metadata.json"
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    title = data.get("title") or root.name
    authors = (data.get("metadata") or {}).get("Author(s)")
    credit = f"{title}. " + (f"Creators listed in the supplied metadata: {authors}. " if authors else "")
    return title, credit + "Artwork and lettering from the supplied chapter files."


def main(argv=None):
    from .progress import report as progress
    parser = argparse.ArgumentParser(description="Make an evidence-linked comic recap.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Reconstruct, read, write, review and render.")
    run.add_argument("--source", required=True, type=Path, help="Series directory, chapter or PDF")
    run.add_argument("--out", required=True, type=Path, help="Reusable output and checkpoint directory")
    run.add_argument("--chapters", type=int, nargs="+", help="One-based chapter positions")
    run.add_argument("--beats-per-chapter", type=int, default=5, choices=range(1, 16), metavar="1..15")
    run.add_argument("--workers", type=int, default=4, choices=range(1, 13), metavar="1..12")
    run.add_argument("--reading", choices=("native", "index"), default="native",
                     help="Native vertical reading or a compact labelled first pass. Both verify critical scenes at full width.")
    run.add_argument("--editor-notes", type=Path, help="Optional JSON list of checked facts with note and refs")
    run.add_argument("--wpm", type=int, choices=range(80, 351), default=230, metavar="80..350")
    run.add_argument("--target-words", type=int, help="Approximate spoken-word budget for this video")
    run.add_argument("--previous-video", type=Path, help="Prior video folder for recap continuity")
    run.add_argument("--chapter-offset", type=int, default=0, help="Number of series chapters before the source folder")
    run.add_argument("--ending", choices=("off", "next", "final"), default="final")
    run.add_argument("--editorial-json",help=argparse.SUPPRESS)
    run.add_argument("--closing-message", help="Optional exact words for the separate closing segment.")
    run.add_argument("--height", type=int, choices=(720,1080), default=1080)
    run.add_argument("--part", action="store_true", help="Produce a story-only volume for later assembly.")
    run.add_argument("--read-only", action="store_true", help="Checkpoint visual observations for a later complete video.")
    series = sub.add_parser("series", help="Download and edit the next configured chapters.")
    series.add_argument("--config", type=Path, default=Path("recap.toml"))
    series.add_argument("--plan", action="store_true")
    series.add_argument("--download-only", action="store_true", help="Cache chapters without model access.")
    series.add_argument("--out", type=Path)
    series.add_argument("--until-done", action="store_true", help="Continue checkpointed local sessions to the configured last chapter.")
    series.add_argument("--combine", action="store_true", help="Join completed volumes into a full-length local MP4.")
    edit = sub.add_parser("render", help="Render an edited story.json using existing local assets.")
    edit.add_argument("--out", required=True, type=Path, help="Existing run folder")
    for command in (run, series, edit):
        command.add_argument("--narrate", action="store_true", help="Generate and sync Gemini Charon narration.")
    args = parser.parse_args(argv)
    if args.command == "series" and args.narrate:
        os.environ["RECAP_NARRATION"] = "1"
    narrated = args.narrate or os.environ.get("RECAP_NARRATION") == "1"
    if args.command == "series":
        from .jobs import prefetch, run_series
        if args.download_only:
            return prefetch(args.config, args.out)
        with args.config.open("rb") as file:
            wait_hours = float(tomllib.load(file).get("session", {}).get("max_quota_wait_hours", 6))
        if not 0 <= wait_hours <= 168:
            parser.error("max_quota_wait_hours must be between 0 and 168")
        waited, next_delay = 0, 120
        while True:
            try:
                report = run_series(args.config, plan_only=args.plan, output_override=args.out)
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 75 or not args.until_done or waited + next_delay > wait_hours*3600:
                    raise
                print(f"Service is busy. Retrying the saved session in {next_delay//60} minutes.", flush=True)
                time.sleep(next_delay)
                waited += next_delay
                next_delay = min(600, next_delay*2)
                continue
            next_delay = 120
            if not args.until_done or args.plan or not report:
                break
        if args.combine and not args.plan:
            progress("assemble")
            from .library import assemble
            for movie in assemble(args.config, args.out):
                print(f"Full video: {movie}", flush=True)
        return report
    out = args.out.resolve()
    if args.command == "render":
        from .render import render
        from .story import write_readthrough
        manifest = json.loads((out / "ingest/manifest.json").read_text(encoding="utf-8"))
        story = json.loads((out / "story.json").read_text(encoding="utf-8"))
        observations = {r["id"]: r for r in json.loads((out / "observations.json").read_text(encoding="utf-8"))}
        observations.update(json.loads((out / "native-checks.json").read_text(encoding="utf-8")))
        manifest["picture_kinds"] = {i: r["kind"] for i, r in observations.items()}
        render(manifest, out / "ingest", story, out / "video", narrated=narrated)
        if story.get("standalone"):
            from .library import package_standalone
            package_standalone(out/"video")
        write_readthrough(out, story, observations)
        from .inspector import write_inspector
        write_inspector(out, manifest, story, observations)
        return
    source = args.source.resolve()
    if args.chapter_offset < 0 or args.target_words is not None and args.target_words < 1:
        parser.error("Use a nonnegative chapter offset and a positive word budget.")
    if out == source or source.is_relative_to(out):
        parser.error("Choose an output folder separate from your source files.")
    out.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with (out / ".running").open("a+b") as lockfile:
        # Advisory locks are released by the OS even if a worker is terminated.
        try:
            if sys.platform == "win32":
                import msvcrt
                lockfile.seek(0)
                msvcrt.locking(lockfile.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another job is already using this output folder.") from exc
        client = Gemini(out / "cache")
        try:
            progress("download")
            manifest = ingest(source, out / "ingest", chapters=args.chapters, chapter_offset=args.chapter_offset)
            source_map = source / ".source-chapters.json"
            if source_map.is_file():
                records = json.loads(source_map.read_text(encoding="utf-8"))
                original_names = {row["ordinal"]: row["name"] for row in records}
                for chapter in manifest["chapters"]:
                    chapter["name"] = original_names[chapter["index"]]
            manifest["title"], manifest["credits"] = metadata(source)
            save_json(out / "ingest" / "manifest.json", manifest)
            print(f"Reconstructed {sum(c['strip_count'] for c in manifest['chapters'])} strips "
                  f"across {len(manifest['chapters'])} chapters.", flush=True)
            progress("read")
            obs = observe(client, manifest, out / "ingest", out, args.workers, native=args.reading == "native")
            if args.read_only:
                print("Chapter reading is saved for the complete video.", flush=True)
                return
            from .continuity import build_outline
            from .story import write_story
            from .render import render, prepare_pictures
            progress("write")
            outline = build_outline(client, manifest, obs, out, args.workers)
            notes = json.loads(args.editor_notes.read_text(encoding="utf-8-sig")) if args.editor_notes else []
            if not isinstance(notes, list) or any(not isinstance(n, dict) or not isinstance(n.get("note"), str)
                    or not isinstance(n.get("refs"), list) or not n["refs"] or any(r not in obs for r in n["refs"])
                    for n in notes):
                raise ValueError("Editor notes require a note and valid source refs in the selected chapters.")
            checked = verify_scenes(client, manifest, out / "ingest", outline["verify_ids"], args.workers)
            save_json(out / "native-checks.json", checked)
            obs.update(checked)
            from .continuity import anchor_verified_names, name_introduction_issues
            outline = anchor_verified_names(outline, checked, manifest)
            save_json(out / "outline.json", outline)
            manifest["picture_kinds"] = {i: r["kind"] for i, r in obs.items()}
            prepare_pictures(manifest, out / "ingest")
            save_json(out / "ingest" / "manifest.json", manifest)
            story = write_story(client, manifest, obs, out, args.beats_per_chapter, outline, checked, notes,
                                wpm=args.wpm, target_words=args.target_words, previous_video=args.previous_video)
            if args.editorial_json:
                from .presentation import editorial_fields
                story["editorial"] = editorial_fields(json.loads(args.editorial_json))
                if args.previous_video:
                    prior = json.loads((args.previous_video/"series-state.json").read_text(encoding="utf-8"))
                    last = prior.get("last_lines",[])
                    story["previous_release_line"] = last[-1] if last else ""
            story.update(direction="balanced", height=args.height, ending=args.ending, closing_message=args.closing_message,
                         standalone=not args.part)
            save_json(out / "story.json", story)
            save_json(out / "name-review.json", name_introduction_issues(outline, story["beats"], manifest))
            render(manifest, out / "ingest", story, out / "video", narrated=narrated)
            if story["standalone"]:
                from .library import package_standalone
                package_standalone(out/"video")
            from .inspector import write_inspector
            write_inspector(out, manifest, story, obs)
            print(f"Recap complete. Files are in {out / 'video'}", flush=True)
        finally:
            save_json(out / "metrics.json", {"elapsed_s": round(time.monotonic()-start, 2),
                                             "calls": client.calls})


if __name__ == "__main__":
    try:
        main()
    except TemporaryServiceLimit as error:
        print(error, file=sys.stderr)
        sys.exit(75)
