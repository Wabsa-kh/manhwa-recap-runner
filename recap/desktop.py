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

import requests

from .connections import SLOTS, gh, install, readiness, setting
from .credentials import get_key, save_key
from .jobs import _job_lock
from .operator import catalog_end, details as project_details, release_fields, runs, usage
from .nim import save_json
from .progress import read as progress_snapshot


ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "dashboard"
VOICE_TARGET = "ManhwaRecap/Gemini"
HOSTED_OPERATOR_TARGET = "ManhwaRecap/HostedOperatorPassword"


def saved_hosted_signin():
    config = progress_snapshot(ROOT/".private"/"hosted-operator.json")
    url = config.get("url","")
    publishable = config.get("publishable_key","")
    email = config.get("email","")
    if not (re.fullmatch(r"https://[a-z0-9]+[.]supabase[.]co",url)
            and re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+",publishable) and email):
        raise ValueError("There is no saved Manhwa dashboard login on this PC.")
    password = get_key(HOSTED_OPERATOR_TARGET,"MANHWA_HOSTED_OPERATOR_PASSWORD")
    if not password:
        raise ValueError("There is no saved operator password on this PC.")
    try:
        response = requests.post(url+"/auth/v1/token?grant_type=password", headers={"apikey":publishable},
                                 json={"email":email,"password":password},timeout=15,allow_redirects=False)
        if response.ok and (access := response.json().get("access_token")):
            return {"url":url,"key":publishable,"token":access}
    except (requests.RequestException,ValueError) as exc:
        raise ValueError("The saved Manhwa login could not reach Supabase.") from exc
    raise ValueError("Supabase rejected the saved Manhwa login.")


def saved_chapters(output):
    chapters = set()
    for ledger in output.glob("checkpoint/*/volumes.json"):
        try:
            records = json.loads(ledger.read_text(encoding="utf-8"))
            chapters.update(c["ordinal"] for part in records for c in part["chapters"])
        except (OSError,ValueError,TypeError,KeyError):
            continue
    return chapters


class Queue:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.ledger = self.root/"queue.json"
        self.jobs = json.loads(self.ledger.read_text(encoding="utf8")) if self.ledger.exists() else []
        self.ready = threading.Condition()
        self.preferences_path = self.root/"preferences.json"
        self.preferences = progress_snapshot(self.preferences_path)
        self.process = None
        self.current = None
        self.closing = False
        self.gemini = get_key(VOICE_TARGET, "GEMINI_API_KEY")
        self.google_pool = get_key("ManhwaRecap/GooglePool", "MANHWA_GOOGLE_KEYS_JSON")
        self.nvidia = get_key()
        for job in self.jobs:
            if job["status"] == "Running":
                job["status"] = "Paused"
        self.save()

    def save(self):
        save_json(self.ledger, self.jobs)

    def add(self, data):
        source = str(data.get("source", "")).strip()
        source_label = None
        mode = data.get("mode")
        if mode == "link":
            if not re.fullmatch(r"https://(?:www\.)?weebcentral\.com/series/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)?/?", source):
                raise ValueError("Enter a WeebCentral series URL.")
            segments = urlsplit(source).path.strip("/").split("/")
            source_label = segments[-1].replace("-", " ")
            source = "https://weebcentral.com/series/" + segments[1]
        elif mode == "folder" and source and Path(source).expanduser().is_dir():
            source = str(Path(source).expanduser().resolve())
        else:
            raise ValueError("Enter a local chapter folder that exists on this PC.")
        first = int(data.get("first",1))
        last = int(data.get("last") or 10000)
        if mode == "folder" and not data.get("last"):
            from .ingest import _sources
            last = len(_sources(Path(source)))
        fields = release_fields(data, int(float(data.get("minutes",10))))
        if not 1 <= first <= last <= 10000:
            raise ValueError("Choose a valid chapter range.")
        narrated = bool(data.get("narrate"))
        with self.ready:
            if narrated and not self.gemini:
                raise ValueError("Add the Gemini key in Audio settings, or clear Generate narration.")
            if any(j["source"] == source and j["last"] == last and j.get("first",1)==first
                   and j["narrate"] == narrated and not j.get("archived")
                   and j["status"] != "Completed" for j in self.jobs):
                raise ValueError("That recap is already in the queue. Use Resume to continue it.")
            job = {"id": uuid.uuid4().hex, "source": source, "mode": mode,
                   "label": str(data.get("title") or "").strip()[:150] or
                   (source_label if mode == "link" else Path(source).name),
                   "first":first, "last":last, "narrate":narrated, **fields, "height":1080, "status":"Queued"}
            self.jobs.append(job)
            self.save()
            self.ready.notify_all()

    def command(self, job):
        folder = self.root/job["id"]
        folder.mkdir(exist_ok=True)
        cli = [sys.executable, "-m", "recap"]
        first = job.get("first",1)
        minutes = job.get("minutes",10)
        closing = job.get("closing")
        if job["mode"] == "folder" and "height" not in job:
            # Existing standalone jobs must keep their original output path and voice cache.
            args = ["run","--source",job["source"],"--out",str(folder/"output"),"--wpm","200",
                    "--height","720","--target-words",str(round(minutes*200)),
                    "--chapters",*map(str,range(first,job["last"]+1))]
            if closing:
                args += ["--closing-message",closing]
        else:
            source = job["source"]
            local_adapter = ""
            if job["mode"] == "folder":
                from .ingest import _sources
                if job["last"] > len(_sources(Path(source))):
                    raise ValueError("The local folder does not contain the full selected chapter range.")
                local_adapter = f'adapter = "local"\npath = {json.dumps(source,ensure_ascii=False)}\n'
                source = Path(source).as_uri()
            link = json.dumps(source,ensure_ascii=False)
            config = folder/"recap.toml"
            custom = f"closing_message = {json.dumps(closing,ensure_ascii=False)}\n" if closing else ""
            editorial = job.get("editorial")
            if editorial is not None:
                encoded = json.dumps(editorial, ensure_ascii=False)
                custom += f"editorial_json = {json.dumps(encoded,ensure_ascii=False)}\n"
            low,high = job.get("part_min",minutes),job.get("part_max",minutes)
            part_settings = f"part_min = {low}\npart_max = {high}\n"
            mode = json.dumps(job.get("release_mode","parts_and_full"))
            config.write_text(f"links = [{link}]\n[session]\nmax_quota_wait_hours = 0\n"
                              f"[video]\nwpm = 200\ntarget_minutes = {minutes}\n"
                              f"{part_settings}height = {job.get('height',720)}\nrelease_mode = {mode}\n"
                              f"max_chapters = 100\nwords_per_chapter = 230\nbeats_per_chapter = 10\n{custom}"
                              f"[source.{link}]\n{local_adapter}first_chapter = {first}\nlast_chapter = {job['last']}\n",
                              encoding="utf8")
            args = ["series","--config",str(config),"--out",str(folder/"output"),"--until-done","--combine"]
        return cli + args + (["--narrate"] if job["narrate"] else [])

    def work(self):
        while True:
            with self.ready:
                self.ready.wait_for(lambda: self.closing or (
                    not self.preferences.get("paused") and any(
                        j["status"] == "Queued" and not j.get("archived") for j in self.jobs)))
                if self.closing:
                    return
                job = next(j for j in self.jobs if j["status"] == "Queued" and not j.get("archived"))
                job["status"] = "Running"
                self.current = job
                self.save()
                log = self.root/job["id"]/"worker.log"
                log.parent.mkdir(exist_ok=True)
                try:
                    if not (self.google_pool or self.gemini):
                        raise ValueError("Connect the Gemini key, then resume.")
                    env = {**os.environ, "GEMINI_API_KEY": self.gemini, "PYTHONUNBUFFERED": "1",
                           "MANHWA_GOOGLE_KEYS_JSON": self.google_pool,
                           "RECAP_PROGRESS_FILE": str(log.parent/"progress.json"),
                           "RECAP_WARM_VOICE": "1",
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
                    output = self.root/job["id"]/"output"
                    last = job["last"]
                    if last == 10000:
                        last = catalog_end(output) or last
                    orders = set(range(job.get("first",1),last+1))
                    completed = (output/"video/recap.mp4").is_file() or (
                        any(output.glob("library/*/full-recap.mp4")) and orders.issubset(saved_chapters(output)))
                    job["status"] = "Completed" if code == 0 and completed else "Needs attention"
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

    def queue_hold(self, paused):
        with self.ready:
            self.preferences["paused"] = bool(paused)
            save_json(self.preferences_path,self.preferences)
            self.ready.notify_all()

    def project(self, job_id):
        with self.ready:
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            if not job:
                raise ValueError("The project no longer exists.")
            return dict(job)

    def settings(self, data):
        with self.ready:
            job = next((j for j in self.jobs if j["id"] == data["id"]), None)
            if not job or job["status"] in {"Running","Completed"}:
                raise ValueError("Pause the active project before editing its settings.")
            title = str(data.get("title") or "").strip()
            if not 1 <= len(title) <= 150:
                raise ValueError("Enter a display name.")
            job.update(release_fields(data), label=title)
            self.save()

    def change(self, job_id, action):
        with self.ready:
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            if not job:
                raise ValueError("The queue item no longer exists.")
            if action == "archive" and job["status"] in {"Paused","Needs attention","Completed"}:
                job["archived"] = True
            elif action == "restore" and job.get("archived"):
                job["archived"] = False
            elif action == "pause" and job["status"] in {"Running", "Queued"} and not job.get("archived"):
                job["status"] = "Paused"
                if job is self.current:
                    self.stop()
            elif action == "resume" and job["status"] in {"Paused", "Needs attention"} and not job.get("archived"):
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
                route = self.root/job["id"]
                row["stage"] = progress_snapshot(route/"progress.json")
                row["parts"] = (sum(1 for _ in route.glob("output/videos/*/*/video/recap.mp4"))
                                or int((route/"output/video/recap.mp4").is_file()))
                chapters = saved_chapters(route/"output")
                if job["last"] == 10000:
                    row["catalog_end"] = catalog_end(route/"output")
                manifest = progress_snapshot(route/"output/ingest/manifest.json")
                row["chapters"] = len(chapters) or (
                    len(manifest.get("chapters", [])) if row["parts"] else 0)
                if job["mode"] == "folder" and manifest.get("chapters"):
                    row["ingested"] = len(manifest["chapters"])
                receipts = [progress_snapshot(path) for path in (route/"output/sources").glob("*/downloaded.json")]
                row["source_chapters"] = max(row["chapters"], row.get("ingested", 0),
                                             sum(len(receipt) for receipt in receipts))
                row["source_pages"] = sum(sum(receipt.values()) for receipt in receipts)
                log = self.root/job["id"]/"worker.log"
                if log.is_file():
                    with log.open("rb") as f:
                        f.seek(max(0, log.stat().st_size-3500))
                        row["log"] = f.read().decode("utf8", errors="replace")
                    for key in (self.gemini,self.nvidia):
                        if key:
                            row["log"] = row["log"].replace(key,"[redacted]")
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
            movies = [movie.with_name("with-ending.mp4")
                      if movie.with_name("with-ending.mp4").is_file() else movie for movie in movies]
            for movie in sorted(movies, key=lambda p: p.stat().st_mtime, reverse=True):
                if not movie.resolve().is_relative_to(ROOT):
                    continue
                relative = movie.relative_to(ROOT).as_posix()
                label = next((j["label"] for j in self.jobs if j["id"] in movie.parts), movie.parent.parent.name)
                project = next((j["id"] for j in self.jobs if j["id"] in movie.parts), None)
                library.append({"label": label, "file": relative, "project":project})
            return {"jobs": rows, "library": library, "gemini": bool(self.gemini or self.google_pool),
                    "nvidia": bool(self.nvidia), "paused": bool(self.preferences.get("paused"))}


def handler(queue, control):
    static = {"/": ("local.html", "text/html; charset=utf-8"),
              "/local.js": ("local.js", "text/javascript; charset=utf-8"),
              "/local.css": ("local.css", "text/css; charset=utf-8"),
              "/cloud/": ("index.html", "text/html; charset=utf-8"),
              "/cloud/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
              "/cloud/style.css": ("style.css", "text/css; charset=utf-8")}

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
            policy = "default-src 'self'; frame-ancestors 'none'"
            if self.path.startswith("/cloud/") or self.path == "/":
                policy += "; connect-src 'self' https://*.supabase.co"
            self.send_header("Content-Security-Policy",policy)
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
            if not self.allowed_host():
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 180000:
                    raise ValueError("Invalid request size.")
                # Drain the bounded body before replying. On Windows, closing a socket
                # with unread request data can reset the client's connection.
                self.connection.settimeout(5)
                body = self.rfile.read(size)
                if not secrets.compare_digest(self.headers.get("X-Recap-Control",""),control):
                    return self.send_error(403)
                data = json.loads(body)
                if self.path == "/api/queue":
                    queue.add(data)
                elif self.path == "/api/control":
                    queue.change(data["id"], data["action"])
                elif self.path == "/api/project":
                    job = queue.project(data["id"])
                    found = project_details(queue.root/job["id"]/"output", job)
                    for part in found["parts"]:
                        path = Path(part["file"]).resolve()
                        part["file"] = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else ""
                    return self.reply(found)
                elif self.path == "/api/project-settings":
                    queue.settings(data)
                elif self.path == "/api/queue-hold":
                    queue.queue_hold(data["paused"])
                elif self.path == "/api/runs":
                    return self.reply(runs())
                elif self.path == "/api/usage":
                    return self.reply(usage(queue.root))
                elif self.path in {"/api/voice","/api/reading-key"}:
                    key = str(data.get("key", "")).strip()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", key):
                        raise ValueError("Enter the provider API key.")
                    with queue.ready:
                        if data.get("remember") and os.name == "nt":
                            if self.path=="/api/voice":
                                save_key(key, VOICE_TARGET)
                            else:
                                save_key(key)
                        if self.path=="/api/voice":
                            queue.gemini = key
                        else:
                            queue.nvidia = key
                elif self.path == "/api/cloud-status":
                    return self.reply(readiness())
                elif self.path == "/api/saved-hosted-signin":
                    return self.reply(saved_hosted_signin())
                elif self.path == "/api/cloud-secret":
                    install(data["kind"],data["content"],data.get("slot","primary"))
                elif self.path == "/api/cloud-settings":
                    setting(data["name"],data["value"])
                elif self.path == "/api/google-login":
                    kind, slot = data["kind"], data["slot"]
                    if os.name != "nt" or kind not in {"drive","colab"} or slot not in SLOTS:
                        raise ValueError("Choose a Windows Google login and a valid account slot.")
                    command = [sys.executable,"-m","recap.connections",kind,slot]
                    if data.get("remote_login"):
                        command.append("--remote-login")
                    # This console is interactive and carries the provider's sign-in prompts.
                    subprocess.Popen(command,cwd=ROOT,creationflags=subprocess.CREATE_NEW_CONSOLE)
                elif self.path == "/api/open":
                    matches = {item["file"] for item in queue.summary()["library"]}
                    if data.get("project"):
                        job = queue.project(data["project"])
                        found = project_details(queue.root/job["id"]/"output",job)
                        matches.update(Path(p["file"]).relative_to(ROOT).as_posix() for p in found["parts"])
                    if data["file"] not in matches:
                        raise ValueError("Video is outside the local library.")
                    movie = (ROOT/data["file"]).resolve()
                    if not movie.is_relative_to(ROOT/"runs"):
                        raise ValueError("Video is outside the local library.")
                    if os.name == "nt":
                        os.startfile(movie)
                    else:
                        webbrowser.open(movie.as_uri())
                elif self.path == "/api/hosted-run":
                    backend = data.get("backend")
                    phase = data.get("phase","production")
                    if backend not in {"auto","github","colab"} or phase not in {"production","download"}:
                        raise ValueError("Choose a worker and a valid production stage.")
                    gh(["workflow","run","production.yml","--ref","main","-f",f"backend={backend}",
                        "-f",f"phase={phase}"])
                else:
                    return self.send_error(404)
            except (KeyError, TypeError, ValueError, OSError) as exc:
                return self.reply({"error": str(exc)}, 400)
            self.reply({"ok": True})

    return LocalHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8771)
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
