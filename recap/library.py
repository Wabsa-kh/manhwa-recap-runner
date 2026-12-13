"""Collect completed local volumes into a long-form video without re-encoding."""
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

from .jobs import load_config
from .nim import save_json


def join(clips, destination):
    """Join compatible H.264 clips with stream copy and atomically publish the MP4."""
    destination = Path(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        scratch = Path(folder)
        playlist = scratch/"clips.ffconcat"
        with playlist.open("w", encoding="utf-8") as stream:
            for clip in clips:
                name = Path(clip).resolve().as_posix()
                if "\n" in name or "\r" in name:
                    raise ValueError("A clip path cannot contain a line break.")
                stream.write("file '" + name.replace("'", "'\\''") + "'\n")
        subprocess.run(["ffmpeg","-loglevel","error","-nostdin","-f","concat","-safe","0",
                        "-i",str(playlist),"-map","0:v:0","-map","0:a:0?","-c","copy","-movflags","+faststart",
                        str(scratch/"joined.mp4")], check=True)
        (scratch/"joined.mp4").replace(destination)


def package_standalone(directory):
    clips = [directory/name for name in ("intro.mp4","recap.mp4","ending.mp4")
             if (directory/name).is_file()]
    destination = directory/"with-ending.mp4"
    if len(clips)>1:
        join(clips,destination)
    else:
        destination.unlink(missing_ok=True)


def assemble(config, override=None):
    root, _, _, _, jobs = load_config(config, override)
    outputs = []
    for job in jobs:
        record = root / "checkpoint" / job["id"] / "volumes.json"
        if not record.exists():
            continue
        rows = sorted(json.loads(record.read_text(encoding="utf-8")), key=lambda r: r["chapters"][0]["ordinal"])
        base = root / "videos" / job["id"]
        dest = root / "library" / job["id"]
        dest.mkdir(parents=True, exist_ok=True)
        parts, scripts, signature, narrated = [], [], [], []
        for row in rows:
            volume = row["volume"]
            if not re.fullmatch(r"chapters-\d+-\d+", volume):
                raise ValueError("Invalid volume in the checkpoint")
            rel = f"{volume}/video/recap.mp4"
            movie = base / rel
            script = base / volume / "script.md"
            if not movie.is_file() or not script.is_file():
                raise FileNotFoundError(f"Restore the completed volume folder before joining: {base / volume}")
            parts.append(movie)
            narrated.append(bool(subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index",
                 "-of", "csv=p=0", str(movie)]).strip()))
            scripts.append(script.read_text(encoding="utf-8"))
            signature.append((volume, movie.stat().st_size, movie.stat().st_mtime_ns, scripts[-1]))
        if not parts:
            continue
        if any(narrated) and not all(narrated):
            raise ValueError("Render every volume with narration before joining it with narrated volumes.")
        selected = [c["ordinal"] for row in rows for c in row["chapters"]]
        ending = parts[-1].with_name("ending.mp4")
        full_range = list(range(job["first"], job["last"]+1))
        complete = selected == full_range
        if rows[-1].get("catalog_end") == selected[-1]:
            complete |= selected == full_range[:len(selected)]
        intro = parts[0].with_name("intro.mp4")
        if intro.is_file():
            parts.insert(0,intro)
            signature.append(("opening",intro.stat().st_size,intro.stat().st_mtime_ns))
        if ending.is_file() and complete:
            parts.append(ending)
            signature.append(("closing", ending.stat().st_size, ending.stat().st_mtime_ns))
        stamp = hashlib.sha256(json.dumps([3, signature]).encode()).hexdigest()
        movie = dest / "full-recap.mp4"
        receipt = dest / "assembly.json"
        if receipt.exists() and movie.is_file() and (dest/"script.md").is_file():
            if json.loads(receipt.read_text(encoding="utf-8")).get("fingerprint") == stamp:
                outputs.append(movie)
                continue
        join(parts, movie)
        (dest/"script.md").write_text("\n\n".join(scripts), encoding="utf-8")
        save_json(receipt, {"fingerprint": stamp, "volumes": [r["volume"] for r in rows]})
        outputs.append(movie)
    return outputs
