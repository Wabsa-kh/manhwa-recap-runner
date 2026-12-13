"""Project settings and dashboard aggregates from production receipts."""
from collections import defaultdict
from datetime import datetime
from json import loads
from threading import Lock
from time import monotonic

from .connections import gh
from .presentation import editorial_fields, ending_line
from .progress import read

_run_lock = Lock()
_run_cache = (0, [])


def release_fields(data, fallback=10):
    low = int(data.get("part_min", fallback))
    high = int(data.get("part_max", fallback))
    if not 1 <= low <= high <= 120:
        raise ValueError("Choose a minimum and maximum from 1 to 120 minutes, in order.")
    minutes = (low+high)/2
    mode = data.get("release_mode", "parts_and_full")
    if mode not in {"parts_and_full","full_only"}:
        raise ValueError("Choose a release format.")
    closing = str(data.get("closing") or "").strip()
    if len(closing) > 600:
        raise ValueError("Use at most 600 characters for the closing message.")
    if closing:
        ending_line("final", closing)
    return {"part_min":low,"part_max":high,"minutes":minutes,"release_mode":mode,"closing":closing,
            "editorial":editorial_fields(data.get("editorial") or {})}


def runs():
    global _run_cache
    with _run_lock:
        if _run_cache[0] and monotonic()-_run_cache[0] < 45:
            return _run_cache[1]
        result = loads(gh(["run","list","--workflow","production.yml","--limit","8","--json",
                           "databaseId,displayTitle,status,conclusion,url,createdAt,updatedAt"]))
        _run_cache = monotonic(), result
        return result


def catalog_end(output):
    counts = []
    for directory in (output/"sources").glob("*"):
        end = read(directory/"catalog-status.json").get("last_chapter")
        if isinstance(end,int):
            counts.append(end)
    return max(counts,default=0)


def details(output, job):
    """Count only the chapters backed by a saved source, read, script, or render."""
    start, end = job.get("first",1), job["last"]
    if end == 10000:
        end = catalog_end(output) or end
    rows = {i:{"chapter":i} for i in range(start,end+1)} if end-start < 200 else {}
    def chapter_row(index):
        if isinstance(index,int) and start <= index <= end:
            return rows.setdefault(index,{"chapter":index})
        return None
    for receipt in (output/"sources").glob("*/downloaded.json"):
        for index,count in read(receipt).items():
            if index.isdigit() and (entry := chapter_row(int(index))) is not None:
                entry.update(download=True,pages=count)
    parts = []
    volumes = [output,*sorted((output/"videos").glob("*/*"))]
    for volume in volumes:
        if not volume.is_dir():
            continue
        manifest = read(volume/"ingest/manifest.json")
        story = read(volume/"story.json")
        narrated = (volume/"video/narration.wav").is_file()
        movie = volume/"video/recap.mp4"
        rendered = movie.is_file()
        read_ids = set()
        try:
            read_ids = {item["id"] for item in loads((volume/"observations.json").read_text(encoding="utf-8"))}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        written_ids = {item["id"] for item in story.get("beats",[]) if "id" in item}
        chapters = []
        for chapter in manifest.get("chapters",[]):
            index = chapter.get("index")
            entry = chapter_row(index)
            if entry is None:
                continue
            chapters.append(index)
            scenes = {scene["id"] for scene in chapter.get("scenes",[]) if not scene.get("empty")}
            entry["name"] = chapter["name"]
            entry["download"] = True
            entry["pages"] = max(entry.get("pages",0), chapter.get("strip_count",0))
            entry["evidence"] = max(entry.get("evidence",0), len(scenes & read_ids))
            entry["read"] = bool(entry.get("read") or (scenes and scenes <= read_ids))
            entry["write"] = bool(entry.get("write") or scenes & written_ids)
            entry["narrate"] = bool(entry.get("narrate") or narrated)
            entry["render"] = bool(entry.get("render") or rendered)
        if rendered and chapters:
            parts.append({"first":min(chapters),"last":max(chapters),
                          "file":str(movie),"narrated":narrated})
    return {"chapters": [rows[index] for index in sorted(rows)], "parts": parts}


def usage(root):
    """Count unique validated NVIDIA responses saved this month."""
    now = datetime.now()
    start = now.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp()
    totals = defaultdict(lambda: {"requests":0,"input":0,"output":0})
    seen = set()
    for pattern in ("*/output/cache/*/*.json","*/output/videos/*/*/cache/*/*.json"):
        for path in root.glob(pattern):
            try:
                if path.name in seen or path.stat().st_mtime < start:
                    continue
            except OSError:
                continue
            receipt = read(path)
            if not receipt.get("model"):
                continue
            counts = receipt.get("usage") or {}
            seen.add(path.name)
            row = totals[receipt["model"]]
            row["requests"] += 1
            row["input"] += counts.get("prompt_tokens") or 0
            row["output"] += counts.get("completion_tokens") or 0
    return [{"model":model,**row} for model,row in sorted(totals.items())]
