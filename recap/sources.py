"""Download selected chapters or import an existing library into an ordered series view."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import os
import re
import shutil
import tempfile
import time
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from PIL import Image

from .ingest import _sources
from .nim import save_json


class SourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class SourceChapter:
    ordinal: int
    name: str
    url: str
    files: tuple[Path, ...] = field(default=(), repr=False)
    pages: tuple[str, ...] = field(default=(), repr=False)


def _id(text):
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def _http(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise SourceError("Supply a direct HTTPS source URL without embedded credentials.")
    return url


def _get(url, referer=None, *, headers=None, stream=False):
    _http(url)
    headers = dict(headers or {})
    if referer:
        headers["Referer"] = referer
    for attempt in range(3):
        try:
            response = requests.get(url, headers=headers, timeout=(10, 40), stream=stream)
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == 2:
                raise SourceError(f"{urlsplit(url).hostname} could not be reached.") from exc
            time.sleep(2**attempt)
            continue
        if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
            delay = response.headers.get("Retry-After", "")
            response.close()
            time.sleep(min(60, int(delay)) if delay.isdigit() else 2**attempt)
            continue
        if not response.ok:
            response.close()
            raise SourceError(f"{urlsplit(url).hostname} returned HTTP {response.status_code}.")
        return response


def _series_key(url):
    parsed = urlsplit(_http(url))
    parts = parsed.path.strip("/").split("/")
    if parsed.hostname not in {"weebcentral.com", "www.weebcentral.com"} or len(parts) < 2 or parts[0] != "series":
        raise SourceError("WeebCentral needs a series URL, for example /series/ID/title.")
    return f"https://weebcentral.com/series/{parts[1]}"


class WeebCentral:
    """Reads the public chapter list and long-strip page list used by the upstream CLI."""

    @staticmethod
    def chapters(url):
        suffix = "/full-chapter-list"
        try:
            soup = BeautifulSoup(_get(_series_key(url)+suffix).content, "html.parser")
            links = soup.select('div[x-data] > a[href*="/chapters/"]')
        except SourceError as first:
            try:
                soup = BeautifulSoup(_get(url).content, "html.parser")
            except SourceError as second:
                raise SourceError(f"Chapter list: {first} Series page: {second}") from second
            if soup.select_one('[hx-get*="full-chapter-list"], a[href*="full-chapter-list"]'):
                raise SourceError("The public series page exposes a partial chapter list.") from first
            links = soup.select('div[x-data] > a[href*="/chapters/"]')
        chapters = []
        seen = set()
        for link in reversed(links):
            target = urljoin(url, link["href"])
            name = link.select_one("span.flex > span")
            if target in seen:
                continue
            if not name or not name.get_text(strip=True):
                raise SourceError("A WeebCentral chapter has no readable name.")
            seen.add(target)
            chapters.append(SourceChapter(len(chapters)+1, name.get_text(strip=True), _http(target)))
        if not chapters:
            raise SourceError("WeebCentral returned no readable chapter list.")
        return chapters

    @staticmethod
    def images(chapter):
        try:
            response = _get(chapter.url.rstrip("/")+"/images?reading_style=long_strip", chapter.url)
            soup = BeautifulSoup(response.content, "html.parser")
            images = soup.select("img[src]")
        except SourceError as first:
            try:
                soup = BeautifulSoup(_get(chapter.url).content, "html.parser")
            except SourceError as second:
                raise SourceError(f"Reader list: {first} Chapter page: {second}") from second
            images = soup.select('#chapter-images img[src], [data-reading-style] img[src], img[src][alt^="Page "]')
        urls = [urljoin(chapter.url, img["src"]) for img in images
                if img["src"] and "broken_image" not in img["src"]]
        # The reader fragment lists image tags in original top-to-bottom order.
        return [_http(url) for url in urls]


class ImageManifest:
    """A user-hosted JSON series with ordered chapters [{name, pages: [URL, ...]}]."""

    @staticmethod
    def chapters(url):
        response = _get(url)
        try:
            items = response.json()["chapters"]
            if not isinstance(items, list) or not items:
                raise ValueError("Missing chapters")
            result = []
            for i, row in enumerate(items, 1):
                if not isinstance(row["name"], str) or not row["name"].strip() or not isinstance(row["pages"], list) or not row["pages"]:
                    raise ValueError("Missing name or pages")
                pages = tuple(_http(urljoin(url, p)) for p in row["pages"])
                result.append(SourceChapter(i, row["name"], url.split("#")[0]+f"#chapter-{i}", pages=pages))
            return result
        except (KeyError, TypeError, ValueError) as exc:
            raise SourceError("Invalid series manifest; each chapter needs a name and ordered page URLs.") from exc

    @staticmethod
    def images(chapter):
        return list(chapter.pages)


# A new platform supplies chapters(url) and images(chapter); the transfer,
# validation, resume and ordered staging behavior is shared.
ADAPTERS = {"weebcentral": WeebCentral, "manifest": ImageManifest}


def _adapter(config):
    name = config.get("adapter")
    if not name or name == "auto":
        url = config.get("url", "")
        if not url and config.get("path"):
            return "local"
        if urlsplit(url).hostname in {"weebcentral.com", "www.weebcentral.com"}:
            return "weebcentral"
        if urlsplit(url).path.lower().endswith(".json"):
            return "manifest"
    if name not in {*ADAPTERS, "local"}:
        raise SourceError("Unknown source adapter; use weebcentral, manifest, or local.")
    return name


def _local(path):
    return [SourceChapter(i, name, files[0].resolve().as_uri(), tuple(files))
            for i, (name, files) in enumerate(_sources(Path(path).resolve()), 1)]


def _mirror(config, adapter):
    if not config.get("local_mirror"):
        return []
    path = Path(config["local_mirror"]).expanduser()
    if not path.exists():
        return []
    meta = path / ".metadata.json"
    if adapter == "weebcentral" and meta.is_file():
        recorded = json.loads(meta.read_text(encoding="utf-8-sig")).get("url")
        if recorded and _series_key(recorded) != _series_key(config["url"]):
            raise SourceError("The local mirror metadata belongs to a different series.")
    return _local(path)


def _library(config, cache_dir):
    key = config.get("url") or str(Path(config["path"]).resolve())
    if _adapter(config) == "weebcentral":
        key = _series_key(key)
    return Path(cache_dir).resolve() / "sources" / _id(_adapter(config) + "\n" + key)


def list_chapters(config, cache_dir):
    adapter = _adapter(config)
    if adapter == "local":
        return _local(config["path"])
    mirror = _mirror(config, adapter)
    if config.get("prefer_local") and mirror:
        print(f"Using {len(mirror)} local mirror chapters.", flush=True)
        return mirror
    catalogue = _library(config, cache_dir) / "catalogue.json"
    try:
        chapters = ADAPTERS[adapter].chapters(_http(config["url"]))
        save_json(catalogue, [{k: v for k, v in asdict(c).items() if k != "files"} for c in chapters])
    except SourceError as exc:
        if catalogue.is_file():
            print(f"{exc} Using the last successful chapter list.", flush=True)
            chapters = [SourceChapter(**item) for item in json.loads(catalogue.read_text(encoding="utf-8"))]
        elif mirror:
            print(f"{exc} Using {len(mirror)} chapters from the configured local mirror.", flush=True)
            return mirror
        else:
            raise SourceError(f"{exc} No saved catalogue or local mirror is available.") from exc
    if mirror:
        existing = {c.name.strip().casefold(): c for c in mirror}
        chapters = [SourceChapter(c.ordinal, c.name, c.url,
                                  existing[c.name.strip().casefold()].files if c.name.strip().casefold() in existing else (),
                                  c.pages) for c in chapters]
    return chapters


def _download_page(directory, n, url, referer):
    prefix = f"{n:05d}-{_id(url)}"
    # A completed page can only appear here following a full decode and atomic rename.
    for file in directory.glob(prefix+".*"):
        if file.suffix.lower() in {".png", ".jpg", ".webp", ".tif", ".bmp", ".avif"}:
            return file
    partial = directory / (prefix+".part")
    record = directory / (prefix+".transfer.json")
    # If a connection dies midway through a large scan, retain the bytes and its
    # server validator. If the file has changed, If-Range causes a fresh 200.
    for attempt in range(3):
        previous = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
        offset = partial.stat().st_size if partial.exists() and previous.get("validator") else 0
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": previous["validator"]})
        try:
            with _get(url, referer, headers=headers, stream=True) as response:
                append = response.status_code == 206
                if append:
                    content_range = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not content_range or int(content_range[1]) != offset:
                        raise SourceError(f"Invalid resume position on page {n}.")
                validator = response.headers.get("ETag") or response.headers.get("Last-Modified")
                if validator and validator.startswith('W/'):
                    validator = response.headers.get("Last-Modified")
                save_json(record, {"validator": validator})
                with partial.open("ab" if append else "wb") as handle:
                    for chunk in response.iter_content(32768):
                        handle.write(chunk)
                if append and partial.stat().st_size != int(content_range[3]):
                    raise requests.ConnectionError("Incomplete byte range")
                break
        except SourceError as exc:
            if offset and "HTTP 416" in str(exc) and attempt < 2:
                record.unlink(missing_ok=True)
                continue
            raise
        except requests.RequestException as exc:
            if attempt == 2:
                raise SourceError(f"Page {n} transfer interrupted. Rerun to resume.") from exc
            time.sleep(2**attempt)
    try:
        with Image.open(partial) as image:
            image.load()
            ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "TIFF": ".tif",
                   "BMP": ".bmp", "AVIF": ".avif"}.get(image.format)
        if not ext:
            raise ValueError("Unsupported image type")
    except (ValueError, OSError) as exc:
        partial.unlink(missing_ok=True)
        record.unlink(missing_ok=True)
        raise SourceError(f"Page {n} of {urlsplit(referer).path} is not a readable comic image.") from exc
    dest = directory / (prefix+ext)
    partial.replace(dest)
    record.unlink(missing_ok=True)
    return dest


@contextmanager
def _chapter_lock(directory):
    with (directory / ".downloading").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _remote_files(adapter, chapter, directory, workers):
    listing = directory / "images.json"
    if chapter.pages:
        urls = list(chapter.pages)
    elif listing.is_file():
        urls = json.loads(listing.read_text(encoding="utf-8"))
    else:
        urls = ADAPTERS[adapter].images(chapter)
    if not urls:
        raise SourceError(f"{chapter.name} returned an empty image list.")
    save_json(listing, urls)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(lambda pair: _download_page(directory, *pair, chapter.url),
                                 enumerate(urls, 1)))


def fetch_selected(config, cache_dir, chapters):
    """Return a series directory containing only the requested chapters, in catalogue order."""
    chapters = sorted(chapters, key=lambda c: c.ordinal)
    if not chapters or len({c.ordinal for c in chapters}) != len(chapters):
        raise SourceError("Choose one or more distinct chapters.")
    adapter = _adapter(config)
    library = _library(config, cache_dir)
    workers = int(config.get("download_workers", 4))
    if not 1 <= workers <= 12:
        raise SourceError("download_workers must be between 1 and 12.")
    parts = []
    for c in chapters:
        files = c.files
        if not files:
            directory = library / "pages" / _id(c.url)
            directory.mkdir(parents=True, exist_ok=True)
            with _chapter_lock(directory):
                files = _remote_files(adapter, c, directory, workers)
        parts.append((c, files))
    identity = [(c.ordinal, c.name, c.url, [(str(f), f.stat().st_size, f.stat().st_mtime_ns) for f in fs])
                for c, fs in parts]
    views = library / "selections"
    views.mkdir(parents=True, exist_ok=True)
    dest = views / _id("view-2\n"+json.dumps(identity))
    if (dest / ".source-chapters.json").is_file():
        return dest
    with tempfile.TemporaryDirectory(dir=views) as temp:
        staged = Path(temp) / "series"
        staged.mkdir()
        chapter_map = []
        for c, files in parts:
            label = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", c.name)[:88].strip(" .") or "Chapter"
            folder = f"{c.ordinal:05d} - {label}"
            if len(files) == 1 and files[0].suffix.lower() == ".pdf":
                pairs = [(files[0], staged / (folder+".pdf"))]
            else:
                (staged / folder).mkdir()
                # Preserve the local edition's filenames in the scene credit ledger and
                # its layout fingerprint. Remote blobs use their original reading ordinal.
                pairs = [(f, staged/folder/(f.name if c.files else f"{i:05d}{f.suffix.lower()}"))
                         for i, f in enumerate(files, 1)]
            for original, target in pairs:
                try:
                    os.link(original, target)
                except OSError:
                    shutil.copy2(original, target)
            chapter_map.append({"ordinal": c.ordinal, "name": c.name, "url": c.url})
        src = Path(config.get("path") or config.get("local_mirror") or ".")
        metadata = {}
        if (config.get("path") or config.get("local_mirror")) and (src/".metadata.json").is_file():
            metadata = json.loads((src/".metadata.json").read_text(encoding="utf-8-sig"))
        if not metadata.get("title"):
            title = (urlsplit(config.get("url", "")).path.rstrip("/").split("/")[-1] or src.name)
            metadata["title"] = config.get("title") or title.replace("-", " ")
        if config.get("url"):
            metadata["url"] = config["url"]
        save_json(staged / ".metadata.json", metadata)
        save_json(staged / ".source-chapters.json", chapter_map)
        try:
            staged.rename(dest)
        except OSError:
            if not (dest / ".source-chapters.json").is_file():
                raise
    return dest
