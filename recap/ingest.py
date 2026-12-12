"""Reassemble webtoon download strips in reading order without a chapter-sized bitmap."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_right
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image, ImageOps
from .scroll import Scroll, write_scroll


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".avif"}
LAYOUT_VERSION = 1


def _natural(path):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", path.name)]


def _images(folder):
    return sorted((p for p in folder.iterdir() if p.is_file()
                   and p.suffix.lower() in IMAGE_SUFFIXES
                   and p.stem.lower() not in {"cover", "thumbnail"}), key=_natural)


def _sources(root):
    if root.is_file():
        if root.suffix.lower() == ".pdf" or root.suffix.lower() in IMAGE_SUFFIXES:
            return [(root.stem, [root])]
        raise ValueError(f"Unsupported comic file: {root.name}")
    if not root.is_dir():
        raise FileNotFoundError(f"Comic source does not exist: {root}")
    chapters = {p.stem.casefold(): (p.stem, [p]) for p in root.iterdir()
                if p.is_file() and p.suffix.lower() == ".pdf"}
    for sub in sorted((p for p in root.iterdir() if p.is_dir()), key=_natural):
        pages = _images(sub)
        if pages:
            chapters[sub.name.casefold()] = (sub.name, pages)
    if chapters:
        return sorted(chapters.values(), key=lambda chapter: _natural(Path(chapter[0])))
    pages = _images(root)
    if pages:
        return [(root.name, pages)]
    raise ValueError(f"No chapter images or PDFs found in {root}")


@dataclass(frozen=True)
class Strip:
    name: str
    path: Path
    page: int | None
    start: int
    end: int


def _rgb(im):
    if "A" in im.getbands() or "transparency" in im.info:
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return im.convert("RGB")


class Chapter:
    def __init__(self, pages, stack):
        self.pdf = None
        self.scroll = None
        self.last = self.last_image = None
        if pages[0].suffix.lower() == ".pdf":
            try:
                from pypdfium2 import PdfDocument
            except ImportError as exc:
                raise RuntimeError("Install pypdfium2 to read chapters supplied only as PDF.") from exc
            self.pdf = PdfDocument(pages[0])
            stack.callback(self.pdf.close)
            parts = []
            for i in range(len(self.pdf)):
                page = self.pdf[i]
                try:
                    w, h = page.get_size()
                finally:
                    page.close()
                parts.append((f"{pages[0].name}#page={i + 1}", pages[0], i, w, h))
            self.width = 800
        else:
            parts = []
            for p in pages:
                with Image.open(p) as im:
                    w, h = im.size
                    if im.getexif().get(274) in (5, 6, 7, 8):
                        w, h = h, w
                parts.append((p.name, p, None, w, h))
            self.width = max(p[3] for p in parts)
        if not parts:
            raise ValueError(f"Chapter has no pages: {pages[0]}")
        self.strips = []
        top = 0
        for name, path, page, w, h in parts:
            height = max(1, round(h * self.width / w)) if self.pdf is not None else h
            self.strips.append(Strip(name, path, page, top, top + height))
            top += height
        self.height = top
        self.ends = [s.end for s in self.strips]

    def tile(self, index):
        if index == self.last:
            return self.last_image
        strip = self.strips[index]
        size = self.width, strip.end - strip.start
        if self.scroll is not None:
            return self.scroll.crop(strip.start, strip.end)
        if strip.page is None:
            with Image.open(strip.path) as raw:
                im = _rgb(ImageOps.exif_transpose(raw))
        else:
            page = self.pdf[strip.page]
            try:
                bitmap = page.render(scale=self.width / page.get_width())
                try:
                    im = _rgb(bitmap.to_pil())
                finally:
                    bitmap.close()
            finally:
                page.close()
        if strip.page is None and im.size != size:
            aligned = Image.new("RGB", size, "white")
            aligned.paste(im, ((self.width-im.width)//2, 0))
            im = aligned
        elif im.size != size:
            im = im.resize(size, Image.Resampling.LANCZOS)
        self.last, self.last_image = index, im
        return im

    def rows(self):
        """Keep only row statistics in memory across the whole episode."""
        spans = np.empty(self.height, dtype=np.uint8)
        details = np.empty(self.height, dtype=np.float32)
        for i, strip in enumerate(self.strips):
            tile = self.tile(i)
            sample = tile.resize((min(tile.width, 160), tile.height), Image.Resampling.BOX)
            pixels = np.asarray(sample)
            region = slice(strip.start, strip.end)
            spans[region] = np.ptp(pixels, axis=1).max(axis=1)
            if sample.width > 1:
                edge = np.abs(np.diff(pixels.astype(np.int16), axis=1)).mean(axis=(1, 2))
            else:
                edge = np.zeros(tile.height)
            chroma = np.ptp(pixels, axis=2).mean(axis=1)
            details[region] = edge + 0.35 * chroma
        return spans, details

    def crop(self, start, end):
        canvas = self.scroll.crop(start, end) if self.scroll else Image.new("RGB", (self.width, end-start))
        names = []
        for i in range(bisect_right(self.ends, start), len(self.strips)):
            strip = self.strips[i]
            if strip.start >= end:
                break
            top, bottom = max(start, strip.start), min(end, strip.end)
            if self.scroll is None:
                region = self.tile(i).crop((0, top - strip.start, self.width, bottom - strip.start))
                canvas.paste(region, (0, top - start))
            names.append(strip.name)
        return canvas, names


def _layout(spans, width):
    # Choose cuts on the reconstructed strip. Source file boundaries play no part.
    height = len(spans)
    flat = spans <= 14
    transitions = np.flatnonzero(np.diff(np.r_[False, flat, False].astype(np.int8)))
    gutters = [(int(a), int(b)) for a, b in zip(transitions[::2], transitions[1::2])
               if b - a >= max(4, round(width * 0.025))]
    target = max(16, round(width * 1.55))
    minimum, maximum = max(8, round(width * 0.78)), max(24, round(width * 2.22))
    start = 0
    cuts = []
    first_gutter = 0
    while height - start > maximum:
        low = start + minimum
        high = min(start + maximum, height - minimum)
        ideal = start + target
        while first_gutter < len(gutters) and gutters[first_gutter][1] < low:
            first_gutter += 1
        candidates = []
        for j in range(first_gutter, len(gutters)):
            a, b = gutters[j]
            if a > high:
                break
            # Use the middle of a genuine gutter. For very long empty expanses,
            # allow the natural reading length to decide where to divide it.
            slack = min((b - a) // 2, max(2, width // 10))
            near = min(max(ideal, a + slack), b - slack)
            y = min(max(near, low), high)
            if a <= y <= b:
                cost = abs(y - ideal) - min(b - a, width // 4) * 0.55
                candidates.append((cost, y))
        if candidates:
            end, kind = min(candidates)[1], "gutter"
        else:
            # Never discard part of a continuous painting. The padded evidence
            # images on both sides carry the same artwork across this cut.
            end, kind = min(ideal, high), "continuation"
        cuts.append((start, end, kind))
        start = end
    cuts.append((start, height, "chapter_end"))
    return cuts


def _focus(details, start, end, width):
    sample = details[start:end]
    window = min(len(sample), max(1, round(width * 0.64)))
    total = np.r_[0.0, np.cumsum(sample, dtype=np.float64)]
    scores = total[window:] - total[:-window]
    index = int(np.argmax(scores))
    return start + index + window // 2, round(float(scores[index]) / window, 2)


def _digest(pages):
    checksum = hashlib.sha256()
    for page in pages:
        name = page.name.encode("utf-8")
        checksum.update(len(name).to_bytes(4, "big"))
        checksum.update(name)
        checksum.update(page.stat().st_size.to_bytes(8, "big"))
        with page.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                checksum.update(block)
    return checksum.hexdigest()


def _write_json(path, data):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        tmp.write("\n")
    Path(tmp.name).replace(path)


def _process(name, index, pages, target, signature):
    with ExitStack() as stack:
        source = Chapter(pages, stack)
        scroll_path = Path("scrolls") / f"chapter-{index:03d}-{signature[:12]}.tif"
        write_scroll(source, target / scroll_path)
        source.scroll = Scroll(target / scroll_path)
        stack.callback(source.scroll.close)
        source.last = source.last_image = None
        spans, details = source.rows()
        width = source.width
        padding = max(1, round(width * 0.17))
        image_dir = Path("images") / f"c{index:03d}-{signature[:12]}-v{LAYOUT_VERSION}"
        (target / image_dir).mkdir(parents=True, exist_ok=True)
        scenes = []
        for n, (start, end, cut) in enumerate(_layout(spans, width), 1):
            identifier = f"c{index:03d}-s{n:03d}"
            top, bottom = max(0, start-padding), min(source.height, end+padding)
            crop, names = source.crop(top, bottom)
            path = image_dir / f"{identifier}.jpg"
            with NamedTemporaryFile(dir=(target / path).parent, delete=False) as tmp:
                crop.save(tmp, format="JPEG", quality=92, subsampling=0, optimize=False)
            Path(tmp.name).replace(target / path)
            active = np.flatnonzero(spans[start:end] > 14)
            bounds = ([int(active[0]) + start - top, int(active[-1]) + 1 + start - top]
                      if len(active) else [start - top, end - top])
            focus, detail = _focus(details, start, end, width)
            scenes.append(dict(id=identifier, image=path.as_posix(), start=start, end=end,
                               context_start=top, context_end=bottom, cut=cut,
                               source_files=names, focus_y=focus - top, detail_score=detail,
                               visual_bounds=bounds, empty=not len(active)))
        return dict(index=index, name=name, width=width, height=source.height,
                    digest=signature, strip_count=len(source.strips), scroll=scroll_path.as_posix(),
                    strips=[{"name": s.name, "start": s.start, "end": s.end} for s in source.strips],
                    scenes=scenes)


def ingest(source, output, chapters=None, chapter_offset=0):
    """Return a manifest and write output/manifest.json plus overlapping JPEGs.

    Chapter selection uses 1-based positions in the naturally sorted source.
    Ranges are half-open, top to bottom, on a common-width vertical strip.
    Each JPEG spans [context_start, context_end); [start, end) owns its events.
    """
    root, target = Path(source).resolve(), Path(output).resolve()
    available = _sources(root)
    chosen = set(range(1, len(available) + 1)) if chapters is None else set(chapters)
    if not chosen or chosen.difference(range(1, len(available) + 1)):
        raise ValueError(f"Choose chapter positions in the range 1 through {len(available)}")
    target.mkdir(parents=True, exist_ok=True)
    cache_dir = target / "layouts"
    cache_dir.mkdir(exist_ok=True)
    result = {"version": LAYOUT_VERSION, "chapters": []}
    for local_index, (name, pages) in enumerate(available, 1):
        if local_index not in chosen:
            continue
        index = local_index + chapter_offset
        signature = _digest(pages)
        cache = cache_dir / f"c{index:03d}-{signature}-v{LAYOUT_VERSION}.json"
        chapter = None
        if cache.exists():
            candidate = json.loads(cache.read_text(encoding="utf-8"))
            if (candidate.get("scroll") and (target / candidate["scroll"]).is_file()
                    and all((target / s["image"]).is_file() for s in candidate["scenes"])):
                chapter = candidate
                if "strips" not in chapter:
                    with ExitStack() as stack:
                        original = Chapter(pages, stack)
                        chapter["strips"] = [{"name": s.name, "start": s.start, "end": s.end}
                                             for s in original.strips]
                    _write_json(cache, chapter)
        if chapter is None:
            chapter = _process(name, index, pages, target, signature)
            _write_json(cache, chapter)
        result["chapters"].append({**chapter, "name": name})
    _write_json(target / "manifest.json", result)
    return result
