"""Local queue and browser dashboard for the existing recap CLI."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import uuid
import webbrowser

from .jobs import _job_lock
from .nim import save_json


ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "dashboard"


class Queue:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.ledger = self.root/"queue.json"
        self.jobs = json.loads(self.ledger.read_text(encoding="utf8")) if self.ledger.exists() else []
        self.ready = threading.Condition()
        self.process = None
        self.current = None
        self.closing = False
        self.gemini = os.environ.get("GEMINI_API_KEY", "")
        for job in self.jobs:
            if job["status"] == "Running":
                job["status"] = "Paused"
        self.save()

    def save(self):
        save_json(self.ledger, self.jobs)

    def add(self, data):
        source = str(data.get("source", "")).strip()
        mode = data.get("mode")
        if mode == "link":
            if not re.fullmatch(r"https://(?:www\.)?weebcentral\.com/series/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)?/?", source):
                raise ValueError("Enter a WeebCentral series URL.")
        elif mode == "folder" and source and Path(source).expanduser().is_dir():
            source = str(Path(source).expanduser().resolve())
        else:
            raise ValueError("Enter a local chapter folder that exists on this PC.")
        last = int(data.get("last", 5))
        if not 1 <= last <= 500:
            raise ValueError("Choose an ending chapter from 1 to 500.")
        narrated = bool(data.get("narrate"))
        with self.ready:
            if narrated and not self.gemini:
                raise ValueError("Add the Gemini key in Audio settings, or clear Generate narration.")
            if any(j["source"] == source and j["last"] == last and j["narrate"] == narrated
                   and j["status"] != "Completed" for j in self.jobs):
                raise ValueError("That recap is already in the queue. Use Resume to continue it.")
            job = {"id": uuid.uuid4().hex, "source": source, "mode": mode,
                   "label": Path(urlsplit(source).path.rstrip("/")).name if mode == "link" else Path(source).name,
                   "last": last, "narrate": narrated, "status": "Queued"}
            self.jobs.append(job)
            self.save()
            self.ready.notify_all()

    def command(self, job):
        folder = self.root/job["id"]
        folder.mkdir(exist_ok=True)
        cli = [sys.executable, "-m", "recap"]
        if job["mode"] == "link":
            link = json.dumps(job["source"])
            config = folder/"recap.toml"
            config.write_text(f"links = [{link}]\n[session]\nmax_quota_wait_hours = 0\n"
                              f"[video]\nwpm = 200\n[source.{link}]\nlast_chapter = {job['last']}\n",
                              encoding="utf8")
            args = ["series", "--config", str(config), "--out", str(folder/"output"),
                    "--until-done", "--combine"]
        else:
            from .ingest import _sources
            last = min(job["last"], len(_sources(Path(job["source"]))))
            args = ["run", "--source", job["source"], "--out", str(folder/"output"), "--wpm", "200",
                    "--chapters", *map(str, range(1, last+1))]
        return cli + args + (["--narrate"] if job["narrate"] else [])

    def work(self):
        while True:
            with self.ready:
                self.ready.wait_for(lambda: self.closing or any(j["status"] == "Queued" for j in self.jobs))
                if self.closing:
                    return
                job = next(j for j in self.jobs if j["status"] == "Queued")
                job["status"] = "Running"
                self.current = job
                self.save()
                log = self.root/job["id"]/"worker.log"
                log.parent.mkdir(exist_ok=True)
                try:
                    env = {**os.environ, "GEMINI_API_KEY": self.gemini, "PYTHONUNBUFFERED": "1",
                           "RECAP_NARRATION": "1" if job["narrate"] else "0"}
                    with log.open("ab") as output:
                        self.process = subprocess.Popen(self.command(job), cwd=ROOT, env=env,
                                                        stdout=output, stderr=subprocess.STDOUT,
                                                        start_new_session=os.name != "nt")
                except (OSError, ValueError, RuntimeError) as exc:
                    job["status"] = "Needs attention"
                    with log.open("a", encoding="utf8") as output:
                        output.write(f"\n{exc}\n")
                    self.current = None
                    self.save()
                    continue
            code = self.process.wait()
            with self.ready:
                if job["status"] == "Running":
                    job["status"] = "Completed" if code == 0 else "Needs attention"
                self.current = self.process = None
                self.save()

    def stop(self):
        if not self.process or self.process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def change(self, job_id, action):
        with self.ready:
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            if not job:
                raise ValueError("The queue item no longer exists.")
            if action == "pause" and job["status"] in {"Running", "Queued"}:
                job["status"] = "Paused"
                if job is self.current:
                    self.stop()
            elif action == "resume" and job["status"] in {"Paused", "Needs attention"}:
                if job["narrate"] and not self.gemini:
                    raise ValueError("Add the Gemini key before resuming this narrated job.")
                job["status"] = "Queued"
            else:
                raise ValueError("This action is unavailable for the current status.")
            self.save()
            self.ready.notify_all()

    def summary(self):
        with self.ready:
            rows = []
            for job in reversed(self.jobs):
                row = dict(job)
                log = self.root/job["id"]/"worker.log"
                if log.is_file():
                    with log.open("rb") as f:
                        f.seek(max(0, log.stat().st_size-3500))
                        row["log"] = f.read().decode("utf8", errors="replace")
                    if self.gemini:
                        row["log"] = row["log"].replace(self.gemini, "[redacted]")
                    progress = re.findall(
                        r"^.*(?:evidence boards|Reconstructed|Reviewed Episode|chapters-\d+-\d+|Assembled|Full video).*",
                        row["log"], flags=re.MULTILINE)
                    if progress:
                        row["progress"] = progress[-1].strip()[:190]
                rows.append(row)
            library = []
            movies = list((ROOT/"runs").glob("*/video/recap.mp4"))
            movies += list(self.root.glob("*/output/**/full-recap.mp4"))
            movies += list(self.root.glob("*/output/video/recap.mp4"))
            for movie in sorted(movies, key=lambda p: p.stat().st_mtime, reverse=True):
                if not movie.resolve().is_relative_to(ROOT):
                    continue
                relative = movie.relative_to(ROOT).as_posix()
                label = next((j["label"] for j in self.jobs if j["id"] in movie.parts), movie.parent.parent.name)
                library.append({"label": label, "file": relative})
            return {"jobs": rows, "library": library, "gemini": bool(self.gemini)}


def handler(queue, control):
    static = {"/": ("local.html", "text/html; charset=utf-8"),
              "/local.js": ("local.js", "text/javascript; charset=utf-8"),
              "/local.css": ("local.css", "text/css; charset=utf-8")}

    class LocalHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def allowed_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def reply(self, data, status=200, mime="application/json"):
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.allowed_host():
                return self.send_error(403)
            if self.path == "/api/status":
                return self.reply({**queue.summary(), "control": control})
            if self.path not in static:
                return self.send_error(404)
            leaf, mime = static[self.path]
            self.reply((ASSETS/leaf).read_bytes(), mime=mime)

        def do_POST(self):
            if (not self.allowed_host() or not secrets.compare_digest(
                    self.headers.get("X-Recap-Control", ""), control)):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid request size.")
                data = json.loads(self.rfile.read(size))
                if self.path == "/api/queue":
                    queue.add(data)
                elif self.path == "/api/control":
                    queue.change(data["id"], data["action"])
                elif self.path == "/api/voice":
                    key = str(data.get("key", "")).strip()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", key):
                        raise ValueError("Enter a valid Gemini API key.")
                    with queue.ready:
                        queue.gemini = key
                elif self.path == "/api/open":
                    matches = {item["file"] for item in queue.summary()["library"]}
                    if data["file"] not in matches:
                        raise ValueError("Video is outside the local library.")
                    movie = ROOT/data["file"]
                    if os.name == "nt":
                        os.startfile(movie)
                    else:
                        webbrowser.open(movie.as_uri())
                else:
                    return self.send_error(404)
            except (KeyError, TypeError, ValueError, OSError) as exc:
                return self.reply({"error": str(exc)}, 400)
            self.reply({"ok": True})

    return LocalHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    root = ROOT/"runs"/"desktop"
    try:
        with _job_lock(root):
            queue = Queue(root)
            with ThreadingHTTPServer(("127.0.0.1", args.port), handler(queue, secrets.token_urlsafe(32))) as server:
                url = f"http://127.0.0.1:{server.server_port}"
                print(f"Manhwa dashboard: {url}", flush=True)
                worker = threading.Thread(target=queue.work, daemon=True)
                worker.start()
                if not args.no_browser:
                    webbrowser.open(url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    with queue.ready:
                        queue.closing = True
                        if queue.current:
                            queue.current["status"] = "Paused"
                            queue.stop()
                        queue.save()
                        queue.ready.notify_all()
    except RuntimeError as exc:
        if "Another series job" not in str(exc):
            raise
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{args.port}")


if __name__ == "__main__":
    main()
