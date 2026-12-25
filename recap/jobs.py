"""Bounded, resumable series jobs driven by a small TOML configuration."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .nim import save_json
from .pacing import word_count


def _number(table, key, default, low, high, *, whole=False):
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be between {low} and {high}")
    if whole and int(value) != value:
        raise ValueError(f"{key} must be a whole number")
    return int(value) if whole else float(value)


def _series_id(link):
    label = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1] or "series"
    label = re.sub(r"[^A-Za-z0-9-]+", "-", label).strip("-")[:52] or "series"
    return f"{label.lower()}-{hashlib.sha256(link.encode()).hexdigest()[:9]}"


def _read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


@contextmanager
def _job_lock(out):
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".series-running").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another series job is using this output folder.") from exc
        yield


def load_config(path, output_override=None):
    path = Path(path).resolve()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    links = data.get("links", [])
    if not isinstance(links, list) or not links or any(not isinstance(x, str) or not x.strip() for x in links):
        raise ValueError("Add at least one series URL to links in the TOML config.")
    if len(set(links)) != len(links):
        raise ValueError("The links list contains the same series more than once.")
    session, video = data.get("session", {}), data.get("video", {})
    out = Path(output_override).resolve() if output_override else (path.parent / data.get("output", "runs/series")).resolve()
    budget = _number(session, "max_chapters", 5, 1, 500, whole=True)
    workers = _number(session, "workers", 4, 1, 12, whole=True)
    minutes = _number(session, "max_minutes", 120, .1, 1440)
    jobs = []
    for link in links:
        options = dict(data.get("source", {}).get(link, {}))
        settings = {**video, **options.pop("video", {})}
        first = _number(options, "first_chapter", 1, 1, 100000, whole=True)
        last = _number(options, "last_chapter", 100000, first, 100000, whole=True)
        for key in ("path", "local_mirror"):
            if key in options:
                options[key] = str((path.parent / options[key]).resolve())
        if "local_mirror" in options and not Path(options["local_mirror"]).exists():
            options.pop("local_mirror")
            options.pop("prefer_local", None)
        reading = settings.get("reading", "native")
        if reading not in {"index", "native"}:
            raise ValueError("reading must be native or index")
        from .presentation import ending_line
        closing = settings.get("closing_message")
        if closing is not None:
            if not isinstance(closing, str):
                raise ValueError("closing_message must be text")
            ending_line("final", closing)
        target = _number(settings, "target_minutes", 2.5, .1, 120)
        low = _number(settings, "part_min", target, .1, 120)
        high = _number(settings, "part_max", target, low, 120)
        if "part_min" in settings or "part_max" in settings:
            target = (low+high)/2
        height = _number(settings, "height", 720, 720, 1080, whole=True)
        if height not in (720,1080):
            raise ValueError("Height must be 720 or 1080")
        from .presentation import editorial_fields
        editorial = (editorial_fields(json.loads(settings["editorial_json"]))
                     if "editorial_json" in settings else None)
        release_mode = settings.get("release_mode") or data.get("release", {}).get("mode") or "parts_and_full"
        if release_mode not in {"parts_and_full","full_only"}:
            raise ValueError("Choose a valid release format")
        jobs.append(dict(closing=closing, editorial=editorial, release_mode=release_mode, height=height,
                         low=low, high=high, link=link, id=_series_id(link), source={**options, "url": link},
                         first=first, last=last, reading=reading,
                         notes=(path.parent / settings["editor_notes"]).resolve() if settings.get("editor_notes") else None,
                         wpm=_number(settings, "wpm", 230, 80, 350, whole=True),
                         minutes=target,
                         density=_number(settings, "words_per_chapter", 110, 20, 2000),
                         limit=_number(settings, "max_chapters", 5, 1, 100, whole=True),
                         beats=_number(settings, "beats_per_chapter", 6, 1, 15, whole=True)))
    return out, budget, workers, minutes, jobs


def _pending(catalog, state, first, last):
    selected = [c for c in catalog if first <= c.ordinal <= last]
    if not selected:
        raise ValueError(f"No chapters match positions {first} through {last} in this source.")
    ids = [c.ordinal for c in selected]
    if ids != list(range(ids[0], ids[-1]+1)):
        raise ValueError("The source adapter returned chapters out of order or with missing ordinals.")
    done = {c["ordinal"]: c for volume in state for c in volume["chapters"]}
    for c in selected:
        prior = done.get(c.ordinal)
        if prior and prior["name"] != c.name and prior.get("url") != c.url:
            raise ValueError(f"Source order changed at chapter {c.ordinal}. Use a fresh output folder to re-index this series.")
    return [c for c in selected if c.ordinal not in done]


def _groups(chapters, size):
    group = []
    for c in chapters:
        if group and (len(group) == size or c.ordinal != group[-1].ordinal+1):
            yield group
            group = []
        group.append(c)
    if group:
        yield group


def _public_id(chapter, *, legacy=False):
    # Expiring download query strings are unnecessary in a durable receipt.
    location = (chapter.url or "").split("?", 1)[0]
    if location.startswith("file:") and not legacy:
        import hashlib

        identity = hashlib.sha256()
        for path in chapter.files:
            with path.open("rb") as image:
                identity.update(hashlib.file_digest(image, "sha256").digest())
        location = "local-sha256:" + identity.hexdigest()
    return {"ordinal": chapter.ordinal, "name": chapter.name, "url": location}


def run_series(config_path, *, plan_only=False, output_override=None):
    from .sources import list_chapters, fetch_selected
    from .progress import report as progress
    out, budget, workers, max_minutes, jobs = load_config(config_path, output_override)
    remaining = budget
    started = time.monotonic()
    report = []
    with _job_lock(out):
        for job in jobs:
            checkpoint = out / "checkpoint" / job["id"]
            state_file = checkpoint / "volumes.json"
            state = _read(state_file, [])
            # Existing volumes pin the stream format for the rest of this project.
            height = state[0].get("height",720) if state else job["height"]
            download_dir = out / "sources" / job["id"]
            catalog = list_chapters(job["source"], download_dir)
            if catalog and not plan_only:
                save_json(download_dir/"catalog-status.json",{"last_chapter":catalog[-1].ordinal})
            pending = _pending(catalog, state, job["first"], job["last"])
            # Keep the first user-specified density and then learn from actual scripts.
            recent = state[-3:]
            density = (sum(v.get("voice_seconds", v["words"]*60/job["wpm"])*job["wpm"]/60 for v in recent)
                       / sum(len(v["chapters"]) for v in recent) if recent else job["density"])
            target = round(job["minutes"] * job["wpm"])
            size = max(1, min(job["limit"], round(target / max(1, density))))
            groups = list(_groups(pending, size))
            active_file = checkpoint / "active-volume.json"
            active = _read(active_file, {})
            if active and not any(v["volume"] == active["volume"] for v in state):
                by_id = {c.ordinal: c for c in pending}
                planned = [r["ordinal"] for r in active["chapters"]]
                if any(i not in by_id for i in planned):
                    raise ValueError("The active video's chapter range is no longer available in the config or catalog.")
                restored = [by_id[i] for i in planned]
                if ([_public_id(c) for c in restored] != active["chapters"]
                        and [_public_id(c, legacy=True) for c in restored] != active["chapters"]):
                    raise ValueError("The active video's source catalog has changed. Use a fresh output folder to re-index.")
                groups = [restored, *_groups([c for c in pending if c.ordinal not in planned], size)]
            else:
                active = {}
            selected_total = sum(job["first"] <= c.ordinal <= job["last"] for c in catalog)
            print(f"{job['id']}: {len(catalog)} available, {selected_total} selected, {len(pending)} pending; "
                  f"about {size} chapters per {job['minutes']:g}-minute video at {job['wpm']} WPM.", flush=True)
            for group in groups:
                elapsed = time.monotonic()-started
                forecast = (sum(v.get("elapsed_s", 0) for v in recent) /
                            sum(len(v["chapters"]) for v in recent) * len(group)) if recent else 0
                if remaining <= 0 or elapsed >= max_minutes*60 or (report and elapsed+forecast > max_minutes*60):
                    break
                first, last = group[0].ordinal, group[-1].ordinal
                volume = f"chapters-{first:04d}-{last:04d}"
                destination = out / "videos" / job["id"] / volume
                current = active if active.get("volume") == volume else {}
                indexed = set(current.get("indexed", [])) if current.get("reading") == job["reading"] else set()
                unread = [c for c in group if c.ordinal not in indexed]
                new = unread[:remaining]
                read_only = len(new) < len(unread)
                inputs = new if read_only else group
                # A short remainder gets a proportionate script. Normal volumes retain the target.
                words = current.get("target_words") or max(10, round(target * len(group)/size))
                action = "indexing" if read_only else "finishing"
                print(f"  {action} {volume}, {len(new)} new chapters, {words} target words: {destination}", flush=True)
                row = {"series": job["id"], "volume": volume, "chapters": [_public_id(c) for c in group],
                       "target_words": words, "wpm": job["wpm"], "status": action,
                       "new_chapters": [c.ordinal for c in new]}
                remaining -= len(new)
                if plan_only:
                    report.append(row)
                    continue
                start = time.monotonic()
                partial = {**row, "indexed": sorted(indexed), "reading": job["reading"],
                           "elapsed_s": current.get("elapsed_s", 0)}
                save_json(active_file, partial)
                progress("download", volume=volume)
                source = fetch_selected(job["source"], download_dir, inputs)
                _remember_downloads(download_dir, source)
                args = [sys.executable, "-m", "recap", "run", "--source", str(source), "--out", str(destination),
                        "--chapter-offset", str(inputs[0].ordinal-1), "--reading", job["reading"], "--workers", str(workers),
                        "--beats-per-chapter", str(job["beats"]), "--wpm", str(job["wpm"]), "--target-words", str(words)]
                final_part = last == min(job["last"],catalog[-1].ordinal)
                full_only = job["release_mode"] == "full_only"
                ending = "final" if final_part else ("off" if full_only else "next")
                args += ["--height",str(height),"--part","--ending",ending]
                if job["closing"]:
                    args += ["--closing-message",job["closing"]]
                editorial = job["editorial"]
                if editorial is not None:
                    if full_only and first != job["first"]:
                        editorial = {**editorial,"intro":"","previous_recap":False}
                    args += ["--editorial-json",json.dumps(editorial,ensure_ascii=False)]
                previous = [v for v in state if v["chapters"][-1]["ordinal"] == first-1]
                if previous:
                    args += ["--previous-video", str(checkpoint / previous[-1]["volume"])]
                if read_only:
                    args += ["--read-only"]
                elif job["notes"]:
                    notes = json.loads(job["notes"].read_text(encoding="utf-8-sig"))
                    scoped = []
                    for note in notes:
                        refs = [r for r in note["refs"] if re.fullmatch(r"c\d+-s\d+", r)
                                and first <= int(r.split("-")[0][1:]) <= last]
                        if refs:
                            scoped.append({**note, "refs": refs})
                    notes_path = destination / "volume-editor-notes.json"
                    save_json(notes_path, scoped)
                    args += ["--editor-notes", str(notes_path)]
                subprocess.run(args, check=True)
                if read_only:
                    partial.update(indexed=sorted(indexed | {c.ordinal for c in new}),
                                   elapsed_s=round(partial["elapsed_s"]+time.monotonic()-start, 1))
                    save_json(active_file, partial)
                    report.append(row)
                    continue
                story = _read(destination / "story.json")
                if not story or not story.get("beats") or not (destination / "video/recap.mp4").is_file():
                    raise RuntimeError(f"The worker did not complete {volume}. Its checkpoints were retained.")
                # Persist just the compact handoff needed when the next worker is fresh.
                handoff = checkpoint / volume
                for name in ("outline.json", "continuity.json", "story.json", "series-state.json"):
                    save_json(handoff / name, json.loads((destination/name).read_text(encoding="utf-8")))
                count = sum(word_count(b["line"]) for b in story["beats"])
                row.update(words=count, estimated_voice_seconds=round(count*60/job["wpm"], 1),
                           status="completed", catalog_end=catalog[-1].ordinal, elapsed_s=round(partial["elapsed_s"]+time.monotonic()-start, 1),
                           github_run=os.getenv("GITHUB_RUN_ID"))
                if runtime := _read(destination/"video/render-timing.json", {}).get("story_seconds"):
                    row["voice_seconds"] = runtime
                state = sorted([*state, row], key=lambda v: v["chapters"][0]["ordinal"])
                save_json(state_file, state)
                active_file.unlink(missing_ok=True)
                report.append(row)
            if remaining == 0:
                break
        if not plan_only:
            save_json(out / "last-session.json", {"volumes": report, "chapters": budget-remaining,
                                                 "elapsed_s": round(time.monotonic()-started, 1)})
    return report


def _remember_downloads(directory, source):
    mark = directory/"downloaded.json"
    cached = _read(mark, {})
    for path in source.iterdir():
        if not path.name[:5].isdigit():
            continue
        count = sum(1 for file in path.iterdir() if file.is_file()) if path.is_dir() else 1
        cached[str(int(path.name[:5]))] = count
    save_json(mark, cached)
    return cached


def prefetch(config_path, output_override=None):
    """Save source chapters independently of reader, writer and TTS availability."""
    from .progress import report
    from .sources import fetch_selected, list_chapters

    out, budget, _, max_minutes, jobs = load_config(config_path, output_override)
    start = time.monotonic()
    with _job_lock(out):
        for job in jobs:
            directory = out/"sources"/job["id"]
            mark = directory/"downloaded.json"
            completed = _read(mark, {})
            catalog = list_chapters(job["source"], directory)
            if catalog:
                save_json(directory/"catalog-status.json",{"last_chapter":catalog[-1].ordinal})
            selected = [c for c in catalog if job["first"] <= c.ordinal <= job["last"]]
            for chapter in selected:
                if str(chapter.ordinal) in completed:
                    continue
                if not budget or time.monotonic()-start >= max_minutes*60:
                    return
                view = fetch_selected(job["source"], directory, [chapter])
                completed = _remember_downloads(directory, view)
                report("download", current=len(completed), total=len(selected))
                print(f"Saved chapter {chapter.ordinal} ({len(completed)}/{len(selected)}).", flush=True)
                budget -= 1
