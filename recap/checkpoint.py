"""Persist accepted volumes during production before publishing their ledger."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .nim import save_json
from .progress import read


def storage_check():
    return ["check", "--download"] if os.environ.get("MANHWA_VERIFY_DOWNLOAD") == "1" else ["cryptcheck"]


def checkpoint(output, remote, marker):
    ledgers = sorted(output.glob("checkpoint/*/volumes.json"))
    sources = [(path,path.read_bytes()) for path in ledgers]
    signature = hashlib.sha256(repr(sources).encode()).hexdigest()
    committed = read(marker)
    if not sources or committed.get("signature")==signature:
        return

    def transfer(path, target):
        for cmd in (["copy",str(path),target],[*storage_check(),str(path),target,"--one-way"]):
            subprocess.run(["rclone",*cmd,"--contimeout","15s","--timeout","30s"],
                           check=True,capture_output=True,timeout=750)

    for ledger,data in sources:
        series = ledger.parent.name
        if not re.fullmatch(r"[A-Za-z0-9_-]+",series):
            raise ValueError("Invalid series checkpoint path.")
        with TemporaryDirectory() as folder:
            stage = Path(folder)
            saved_volumes = committed.setdefault("volumes",{})
            for row in json.loads(data):
                volume = row["volume"]
                if not re.fullmatch(r"chapters-\d+-\d+",volume):
                    raise ValueError("Invalid accepted volume.")
                existing = output/"videos"/series/volume
                if not (existing/"video/recap.mp4").is_file():
                    raise ValueError("Accepted volume is missing its video.")
                key = f"{series}/{volume}"
                stamp = hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
                if saved_volumes.get(key)==stamp:
                    continue
                transfer(existing,remote+f"/videos/{series}/{volume}")
                handoff = ledger.parent/volume
                transfer(handoff,remote+f"/checkpoint/{series}/{volume}")
                saved_volumes[key]=stamp
                save_json(marker,committed)
            (stage/"volumes.json").write_bytes(data)
            transfer(stage,remote+f"/checkpoint/{series}")
    committed["signature"] = signature
    save_json(marker,committed)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    parser.add_argument("remote")
    parser.add_argument("marker",type=Path)
    args = parser.parse_args()
    try:
        checkpoint(args.output,args.remote.rstrip("/"),args.marker)
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        raise SystemExit("Incremental checkpoint could not be verified. It will retry.")
