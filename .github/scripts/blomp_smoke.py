"""Validate the isolated Log Into The Future chapter-one storage test."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

LINK = "https://weebcentral.com/series/01J76XYHESV0S029GSEE21WD06/Log-Into-The-Future"
CHAPTER = "https://weebcentral.com/chapters/01J76XZ97DCECY3FTD931KSQ0A"
PAGE_ROOT = "https://official.lowee.us/manga/Log-Into-The-Future"
PAGE_COUNT = 44


def make_config(path):
    template = path.read_text(encoding="utf-8")
    template = template.replace("https://example.org/replace-with-your-series", LINK)
    template = template.replace("max_chapters = 5", "max_chapters = 1", 1)
    template = template.replace("[video]", "[video]\nheight = 1080", 1)
    path.write_text(template + "\nfirst_chapter = 1\nlast_chapter = 1\n", encoding="utf-8")


def fetch_chapter(root):
    from recap.sources import _download_page

    chapter = root / "Chapter 1"
    chapter.mkdir(parents=True, exist_ok=True)
    # These ordered public image URLs were verified in the normal chapter reader.
    def download(page):
        return _download_page(chapter, page, f"{PAGE_ROOT}/0001-{page:03}.png", CHAPTER)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(download, range(1, PAGE_COUNT + 1)))
    print(f"Staged all {PAGE_COUNT} Chapter 1 pages from the public reader.")


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def receipt(root):
    videos = sorted(root.glob("library/*/full-recap.mp4"))
    ledgers = sorted(root.glob("checkpoint/*/volumes.json"))
    if len(videos) != 1 or len(ledgers) != 1:
        raise ValueError("Smoke test needs one completed recap and its accepted chapter ledger.")
    if not videos[0].with_name("assembly.json").is_file():
        raise ValueError("The smoke recap has no assembly receipt.")
    rows = json.loads(ledgers[0].read_text(encoding="utf-8"))
    chapters = [chapter["ordinal"] for row in rows for chapter in row["chapters"]]
    if chapters != [1]:
        raise ValueError("The smoke test must cover exactly the first chapter.")
    return {"files": {p.relative_to(root).as_posix(): digest(p) for p in (*videos, *ledgers)}}


def verify(root):
    saved = json.loads((root/"smoke-verification.json").read_text(encoding="utf-8"))
    if receipt(root) != saved:
        raise ValueError("The restored recap or chapter ledger differs from the original.")
    video = next(root.glob("library/*/full-recap.mp4"))
    data = json.loads(subprocess.check_output(["ffprobe","-v","error","-show_entries",
        "stream=codec_type,width,height","-of","json",str(video)]))
    if not any(s.get("codec_type")=="video" and (s.get("width"),s.get("height"))==(1920,1080)
               for s in data["streams"]) or not any(s.get("codec_type")=="audio" for s in data["streams"]):
        raise ValueError("The restored clip requires 1080p video and a narration track.")
    subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(video),"-f","null","-"],check=True)
    print("Verified chapter 1, 1080p video, narration, and restored SHA-256 receipts.")


if __name__ == "__main__":
    action, path = sys.argv[1], Path(sys.argv[2])
    if action == "config":
        make_config(path)
    elif action == "fetch":
        fetch_chapter(path)
    elif action == "record":
        (path/"smoke-verification.json").write_text(json.dumps(receipt(path)),encoding="utf-8")
    elif action == "verify":
        verify(path)
    else:
        raise SystemExit("Unknown smoke test operation.")
