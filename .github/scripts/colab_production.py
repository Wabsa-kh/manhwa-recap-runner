"""Execute the same worker inside a disposable Colab session."""
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tarfile


job = Path("/content/manhwa-job")
job.mkdir(exist_ok=True)
secret = Path("/content/manhwa-model.json")
env = {**os.environ, **json.loads(secret.read_text(encoding="utf-8"))}
env["RECAP_WARM_VOICE"] = "1"
env["RECAP_PROGRESS_FILE"] = str(job/"output/.production-progress.json")
secret.unlink()
with tarfile.open("/content/manhwa-job.tar") as package:
    package.extractall(job, filter="data")
code = 1
try:
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        subprocess.run(["apt-get", "update", "-qq"], check=True)
        subprocess.run(["apt-get", "install", "-y", "ffmpeg"], check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt",
                    "faster-whisper==1.2.1"], cwd=job, check=True)
    code = subprocess.run(["timeout", "200m", sys.executable, "-m", "recap", "series",
                           "--config", "recap.toml", "--out", "output", "--until-done",
                           "--narrate", "--combine"], cwd=job, env=env).returncode
finally:
    (job/"worker-status").write_text(str(code if code >= 0 else 1), encoding="ascii")
    subprocess.run(["tar", "--exclude=*.tmp", "--exclude=.recap-render-*", "-cf",
                    "/content/manhwa-output.tar", "output", "worker-status"], cwd=job, check=True)
