"""Collect completed local volumes into a long-form video without re-encoding."""
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

from .jobs import load_config
from .nim import save_json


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
            parts.append(f"file '{rel}'\n")
            narrated.append(bool(subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index",
                 "-of", "csv=p=0", str(movie)]).strip()))
            scripts.append(script.read_text(encoding="utf-8"))
            signature.append((volume, movie.stat().st_size, movie.stat().st_mtime_ns, scripts[-1]))
        if not parts:
            continue
        if any(narrated) and not all(narrated):
            raise ValueError("Render every volume with narration before joining it with narrated volumes.")
        stamp = hashlib.sha256(json.dumps([2, signature]).encode()).hexdigest()
        movie = dest / "full-recap.mp4"
        receipt = dest / "assembly.json"
        if receipt.exists() and movie.is_file() and (dest/"script.md").is_file():
            if json.loads(receipt.read_text(encoding="utf-8")).get("fingerprint") == stamp:
                outputs.append(movie)
                continue
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=base, suffix=".ffconcat", delete=False) as file:
            file.writelines(parts)
            playlist = Path(file.name)
        try:
            with tempfile.TemporaryDirectory(dir=dest) as folder:
                tmp = Path(folder)
                subprocess.run(["ffmpeg","-loglevel","error","-nostdin","-f","concat","-safe","1",
                                "-i",str(playlist),"-map","0:v:0","-map","0:a:0?","-c","copy","-movflags","+faststart",
                                str(tmp/movie.name)], check=True)
                (tmp/"script.md").write_text("\n\n".join(scripts), encoding="utf-8")
                (tmp/movie.name).replace(movie)
                (tmp/"script.md").replace(dest/"script.md")
                save_json(receipt, {"fingerprint": stamp, "volumes": [r["volume"] for r in rows]})
        finally:
            playlist.unlink(missing_ok=True)
        outputs.append(movie)
    return outputs
