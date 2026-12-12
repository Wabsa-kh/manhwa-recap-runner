"""Locate whole illustrated panels on the chapter master, independently of OCR windows."""

import json
from bisect import bisect_right
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image

from .scroll import Scroll


VERSION = 2


def _thumbnail(scroll):
    step = max(1, (scroll.width + 159)//160)
    width = max(1, (scroll.width+step-1)//step)
    chunks = []
    for y in range(0, scroll.height, step*300):
        end = min(scroll.height, y+step*300)
        im = scroll.crop(y, end)
        chunks.append(np.asarray(im.resize((width, (end-y+step-1)//step), Image.Resampling.BOX)))
    return np.concatenate(chunks), step


def _gutters(arr):
    # Require nearly the full row to have the same tone. This allows scanner
    # noise and registration specks while retaining linework and narrow faces.
    margin = max(1, arr.shape[1]//65)
    ordered = np.partition(arr, [margin, arr.shape[1]-margin-1], axis=1)
    lo = ordered[:,margin].astype(np.int16)
    hi = ordered[:,-margin-1].astype(np.int16)
    neutral = (hi.max(axis=1) < 60) | (lo.min(axis=1) > 209)
    return ((hi-lo).max(axis=1) < 13) & neutral


def _horizontal_bounds(art):
    # Keep a sliver of the original gutter around a panel, preserving its ink outline.
    x = _gutters(art.swapaxes(0,1)) if len(art) > 3 else np.zeros(art.shape[1], bool)
    actual = np.flatnonzero(~x)
    if not len(actual):
        return 0, art.shape[1]
    return max(0, int(actual[0])-1), min(art.shape[1], int(actual[-1])+2)


def _grade(arr):
    if min(arr.shape[:2]) < 10:
        return 0
    a = np.asarray(Image.fromarray(arr).resize((96,96), Image.Resampling.BOX), dtype=np.float32)
    gray = a.mean(axis=2)
    chroma = np.ptp(a, axis=2)
    mid = np.mean((gray > 33) & (gray < 222))
    saturated = np.mean(chroma > 25)
    edges = np.abs(np.diff(gray, axis=1))
    texture = np.mean(edges > 8)
    deviation = np.abs(a-np.median(a, axis=1, keepdims=True)).max(axis=2)
    ink_per_row = (deviation > 16).mean(axis=1)
    # Estimate how much of the panel contains heterogeneous local art. White
    # bubbles with a few words and graphic X marks tend to have little tonal
    # range outside the hard letter edges, even when their global contrast is high.
    tiles = gray.reshape(8,12,8,12)
    busy = np.mean(tiles.std(axis=(1,3)) > 13)
    bins = (a[:,:,0]//32)*64 + (a[:,:,1]//32)*8 + a[:,:,2]//32
    dominant = np.bincount(bins.astype(int).ravel(), minlength=512).max()/bins.size
    if (gray.std() < 14 or texture < .023 or mid < .12 or busy < .15
            or (np.mean(ink_per_row < .08) > .55 and np.mean(ink_per_row > .30) < .27)
            or (saturated < .065 and (mid < .42 or dominant > .64))
            or (dominant > .82 and saturated < .15)):
        return 0
    score = (.26*min(1, mid/.58) + .19*min(1, saturated/.4)
             + .22*min(1, texture/.19) + .20*busy + .13*min(1, (1-dominant)/.72))
    return round(100*score, 1)


def _panels(scroll):
    raster, step = _thumbnail(scroll)
    white = _gutters(raster)
    changes = np.flatnonzero(np.diff(np.r_[False, white, False].astype(np.int8)))
    gaps = [(a,b) for a,b in zip(changes[::2], changes[1::2]) if (b-a)*step >= max(6, scroll.width*.012)]
    results = []
    prior = 0
    for lo, hi in [*gaps, (len(raster), len(raster))]:
        a,b = int(prior), int(lo)
        prior = hi
        if (b-a)*step < scroll.width*.13 or (b-a)*step > scroll.width*4.7:
            # A long uninterrupted painting needs more evidence than arbitrary
            # fixed-height crops can supply. Leave that span out of the picture pool.
            continue
        piece = raster[a:b]
        left,right = _horizontal_bounds(piece)
        width, height = (right-left)*step, (b-a)*step
        if width < scroll.width*.18 or not .2 <= width/height <= 4.0:
            continue
        score = _grade(piece[:,left:right])
        if not score:
            continue
        border = max(2, round(scroll.width*.004))
        box = [max(0,left*step-border), max(0,a*step-border),
               min(scroll.width,right*step+border), min(scroll.height,b*step+border)]
        results.append({"box":box,"score":score})
    return results


def _choose(scene, panels, ends, width):
    a, b = scene["start"], scene["end"]
    focus = scene.get("context_start", a) + scene.get("focus_y", (b-a)/2)
    best, best_rank = None, -1
    for i in range(bisect_right(ends, a), len(panels)):
        p = panels[i]
        _,top,_,bottom = p["box"]
        if top >= b:
            break
        overlap = min(bottom,b)-max(top,a)
        if overlap < max(20, .17*min(b-a,bottom-top)):
            continue
        distance = max(0, focus-bottom, top-focus)
        proximity = 1/(1+distance/(width*.42))
        rank = p["score"] * (.60+.24*proximity+.16*min(1,overlap/min(b-a,bottom-top)))
        if rank > best_rank:
            best, best_rank = p, rank
    return best


def _write_json(path, data):
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        json.dump(data, handle, ensure_ascii=False)
    Path(handle.name).replace(path)


def _inventory(chapter, root):
    directory = root / "pictures" / f"c{chapter['index']:03}-{chapter['digest'][:12]}-v{VERSION}"
    directory.mkdir(parents=True, exist_ok=True)
    index = directory/"index.json"
    if index.is_file():
        cached = json.loads(index.read_text(encoding="utf-8"))
        if all(not p.get("picture_path") or (root/p["picture_path"]).is_file() for p in cached.values()):
            return cached
    scroll = Scroll(root/chapter["scroll"])
    try:
        panels = _panels(scroll)
        ends = [p["box"][3] for p in panels]
        rows = {}
        for s in chapter["scenes"]:
            p = _choose(s, panels, ends, chapter["width"])
            if p is None:
                rows[s["id"]] = {"picture_ok":False, "picture_score":0}
                continue
            x1,y1,x2,y2 = p["box"]
            key = f"c{chapter['index']:03}-y{y1:07}-{y2:07}"
            file = directory/(key+".jpg")
            if not file.is_file():
                crop = scroll.crop(y1,y2).crop((x1,0,x2,y2-y1))
                with NamedTemporaryFile(dir=directory, delete=False) as tmp:
                    crop.save(tmp, format="JPEG", quality=94, subsampling=0)
                Path(tmp.name).replace(file)
            rows[s["id"]] = {"picture_ok":True, "picture_score":p["score"],
                             "picture_key":key, "picture_path":file.relative_to(root).as_posix(),
                             "picture_box":p["box"], "picture_span":[y1,y2]}
    finally:
        scroll.close()
    _write_json(index, rows)
    return rows


def prepare_pictures(manifest, ingest_dir):
    """Enrich scenes with natural panel crops, source extents, grades and strip provenance."""
    root = Path(ingest_dir)
    kinds = manifest.get("picture_kinds", {})
    for chapter in manifest["chapters"]:
        if not chapter.get("scroll"):
            continue
        rows = _inventory(chapter, root)
        for scene in chapter["scenes"]:
            row = rows[scene["id"]]
            scene.update(row)
            if kinds.get(scene["id"], "story") != "story":
                scene["picture_ok"] = False
            if not row["picture_ok"]:
                continue
            a,b = row["picture_span"]
            if chapter.get("strips"):
                names = [s["name"] for s in chapter["strips"] if s["end"] > a and s["start"] < b]
            else:
                names = [name for s in chapter["scenes"] if s["end"] > a and s["start"] < b
                         for name in s.get("source_files", [])]
            scene["picture_sources"] = list(dict.fromkeys(names))
    return manifest
