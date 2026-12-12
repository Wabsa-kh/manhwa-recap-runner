"""Stage a series from the checkout or a signed HTTPS ZIP for GitHub Actions."""

import argparse
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".avif"}
MAX_DOWNLOAD = 1024 ** 3
MAX_EXPANDED = 3 * 1024 ** 3
MAX_ENTRIES = 20_000


def relative_parts(name):
    if "\\" in name or ":" in name or any(ord(char) < 32 for char in name):
        raise ValueError("Invalid character in a source path.")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Source paths must stay inside the selected folder.")
    return path.parts


def validate_url(url):
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
        valid = valid and all(ord(char) > 32 for char in url)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("RECAP_SOURCE_URL must be a direct HTTPS download URL.")


class HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_zip(url, target):
    validate_url(url)
    opener = build_opener(HttpsRedirect())
    try:
        with opener.open(Request(url), timeout=120) as response, target.open("xb") as output:
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    raise OverflowError
                output.write(chunk)
    except HTTPError as error:
        raise ValueError(f"Source download returned HTTP {error.code}. Check the signed URL.") from None
    except OverflowError:
        raise ValueError("The source ZIP exceeds 1 GiB.") from None
    except Exception:
        # HTTP clients can include the full signed URL in their exceptions.
        raise ValueError("Source download failed. Check connectivity and the signed URL.") from None


def extract_zip(archive, destination):
    """Extract regular image/PDF inputs. Check all member paths before writing."""
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if len(entries) > MAX_ENTRIES or sum(item.file_size for item in entries) > MAX_EXPANDED:
            raise ValueError("Source ZIP exceeds 20,000 entries or 3 GiB expanded.")
        selected = []
        names = set()
        for item in entries:
            parts = relative_parts(item.filename)
            if not parts:
                raise ValueError("Empty ZIP member path.")
            mode = stat.S_IFMT(item.external_attr >> 16)
            if mode not in {0, stat.S_IFREG, stat.S_IFDIR} or item.flag_bits & 1:
                raise ValueError("ZIP contains a link, special file, or encrypted entry.")
            if item.is_dir() or "__MACOSX" in parts or any(p.startswith(".") for p in parts[:-1]):
                continue
            filename = Path(parts[-1])
            if filename.suffix.lower() not in IMAGE_TYPES | {".pdf"} and filename.name != ".metadata.json":
                continue
            name = "/".join(parts).casefold()
            if name in names:
                raise ValueError("ZIP has duplicate source file names.")
            names.add(name)
            selected.append((item, parts))
        if not selected:
            raise ValueError("ZIP contains no source files.")
        destination.mkdir()
        for item, parts in selected:
            target = destination.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer, length=1024 * 1024)


def series_folder(base, subfolder):
    folder = base.joinpath(*relative_parts(subfolder))
    if not folder.is_dir() or base.is_symlink() or not folder.resolve().is_relative_to(base.resolve()):
        raise ValueError("Series folder does not exist inside the input directory.")
    for entry in (folder, *folder.rglob("*")):
        if entry.is_symlink():
            raise ValueError("The selected series must contain regular files and directories.")
    if not subfolder.strip() or subfolder == ".":
        # ZIP tools commonly wrap a series in one or more otherwise empty folders.
        # A single episode is itself a valid series and must keep its chapter name.
        while True:
            files = list(folder.iterdir())
            children = [p for p in files if p.is_dir() and not p.name.startswith(".") and p.name != "__MACOSX"]
            if len(children) != 1 or any(
                p.is_file() and p.suffix.lower() in IMAGE_TYPES | {".pdf"} for p in files
            ):
                break
            if not any(p.is_dir() or p.suffix.lower() == ".pdf" or p.name == ".metadata.json"
                       for p in children[0].iterdir()):
                break
            folder = children[0]
    if not any(p.is_file() and p.suffix.lower() in IMAGE_TYPES | {".pdf"} for p in folder.rglob("*")):
        raise ValueError("The selected series contains no images or PDFs.")
    return folder.resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["archive", "checkout"], required=True)
    parser.add_argument("--subfolder", default="")
    args = parser.parse_args()
    if args.mode == "checkout":
        folder = series_folder(Path(os.environ["GITHUB_WORKSPACE"]) / "data", args.subfolder)
    else:
        url = os.getenv("RECAP_SOURCE_URL")
        if not url:
            raise ValueError("Set the RECAP_SOURCE_URL repository secret for archive input.")
        runner_temp = Path(os.environ["RUNNER_TEMP"])
        staged = runner_temp / "recap-source"
        if staged.exists():
            raise ValueError("The runner already has a staged input folder.")
        with tempfile.TemporaryDirectory(dir=runner_temp) as temporary:
            work = Path(temporary)
            download_zip(url, work / "source.zip")
            extract_zip(work / "source.zip", work / "source")
            selected = series_folder(work / "source", args.subfolder)
            relative = selected.relative_to((work / "source").resolve())
            (work / "source").rename(staged)
        folder = staged / relative
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"folder={folder}", file=output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, zipfile.BadZipFile) as error:
        print(f"Input error: {error}", file=sys.stderr)
        sys.exit(2)
