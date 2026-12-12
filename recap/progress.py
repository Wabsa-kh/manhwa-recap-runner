"""Small, shareable production snapshots. Media, scripts and credentials stay private."""
import json
import os
from pathlib import Path
import time

from .nim import save_json


STAGES = ("download", "read", "write", "narrate", "render", "assemble", "upload")


def read(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def report(stage, *, current=None, total=None, volume=None):
    path = os.getenv("RECAP_PROGRESS_FILE")
    if not path:
        return
    snapshot = read(path)
    if volume is not None and snapshot.get("volume") != volume:
        snapshot = {"volume": volume, "stages": {}}
    stages = snapshot.setdefault("stages", {})
    previous = snapshot.get("stage")
    if stage in STAGES:
        if previous in STAGES and STAGES.index(previous) < STAGES.index(stage):
            stages.setdefault(previous, {})["state"] = "done"
        stages.setdefault(stage, {})["state"] = "running"
        if current is not None and total is not None:
            stages[stage].update(current=current,total=total)
    snapshot.update(stage=stage, updated=int(time.time()))
    save_json(path,snapshot)
