"""Render sourced comic panels and an editable Shotcut timeline from the same cut."""

import csv
import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .nim import save_json
from .pictures import prepare_pictures
from .pacing import seconds_for_line, word_count
from .presentation import release_messages
from .transitions import select as select_transition


WIDTH, HEIGHT, FPS = 1280, 720, 24
SCALE = Image.Resampling.LANCZOS


def _run(args):
    result = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                             "-y", *map(str, args)], capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-1800:])
    return result.stdout


def _streaks(mask):
    """Half-open runs of true rows, including runs touching the outer edges."""
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype(np.int8), 0]))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def _paper_rows(arr):
    # Both black gutters and white margins occur in these chapters. A caption
    # can occupy only a few columns; make the blank test deliberately narrow.
    lo, hi = np.percentile(arr, [1, 99], axis=1)
    return ((hi - lo).max(axis=1) < 15) & ((hi.max(axis=1) < 48) | (lo.min(axis=1) > 212))


def _trim_columns(im):
    view = np.asarray(im.resize((min(im.width, 500), min(im.height, 350))))
    allowed = ~_paper_rows(view.swapaxes(0, 1))
    locs = np.flatnonzero(allowed)
    if len(locs) < 12:
        return im
    step = im.width / len(allowed)
    pad = max(4, int(im.width * .012))
    return im.crop((max(0, int(locs[0] * step) - pad), 0,
                    min(im.width, math.ceil((locs[-1] + 1) * step) + pad), im.height))


def _art_regions(im, focus):
    """Find illustrated islands between gutters while retaining drawn content edges."""
    ratio = min(1, 180 / im.width)
    thumb = im.resize((max(1, round(im.width * ratio)), max(1, round(im.height * ratio))))
    arr = np.asarray(thumb)
    blank = _paper_rows(arr)
    runs = [(a, b) for a, b in _streaks(blank) if b - a >= max(4, round(22 * ratio))]
    spans = []
    previous = 0
    for a, b in [*runs, (len(blank), len(blank))]:
        if a - previous >= max(5, round(46 * ratio)):
            spans.append((previous, a))
        previous = b
    if not spans:
        return [(0, 1.0, _trim_columns(im))]
    candidates = []
    for a, b in spans:
        area = arr[a:b].astype(float)
        chroma = np.ptp(area, axis=2)
        gray = area.mean(axis=2)
        tones = np.mean((gray > 30) & (gray < 220))
        chromatic = np.mean(chroma > 20)
        texture = min(1, np.mean(np.abs(np.diff(gray, axis=1))) / 9) if gray.shape[1] > 1 else 0
        # An isolated speech bubble remains available, but an illustration
        # is usually the more legible anchor at viewing distance.
        richness = .12 + .52 * tones + .34 * chromatic + .22 * texture
        size = min(1, (b-a) / max(1, thumb.width * .68))
        center = (a+b) / (2*ratio)
        affinity = 1 / (1 + abs(center-focus) / max(im.width, im.height * .36))
        score = richness * (.36 + .64*size) * (.5 + .5*affinity)
        pad = min(7, max(1, round(im.width * .006)))
        top, bottom = max(0, math.floor(a / ratio)-pad), min(im.height, math.ceil(b / ratio)+pad)
        crop = _trim_columns(im.crop((0, top, im.width, bottom)))
        candidates.append((a, score, crop))
    return sorted(candidates, key=lambda part: -part[1])


def _scene_panels(scene, ingest_dir, focus=None):
    if scene.get("picture_ok") and scene.get("picture_path"):
        with Image.open(ingest_dir / scene["picture_path"]) as natural:
            return [(0, scene["picture_score"]/100, natural.convert("RGB"))]
    with Image.open(ingest_dir / scene["image"]) as source:
        source = ImageOps.exif_transpose(source).convert("RGB")
        width, height = source.size
        raw_focus = float(scene.get("focus_y", height / 2)) if focus is None else float(focus)*height
        top, bottom = scene.get("visual_bounds", [0, height])
        top = min(max(0, int(top)), height-1)
        bottom = min(height, max(0, int(bottom)))
        if bottom - top < min(80, height // 3):
            top, bottom = 0, height
        return _art_regions(source.crop((0, top, width, bottom)), raw_focus-top)


def _place(canvas, panel, box):
    x, y, w, h = box
    scale = min(w / panel.width, h / panel.height)
    nw, nh = max(1, round(panel.width * scale)), max(1, round(panel.height * scale))
    piece = panel.resize((nw, nh), SCALE)
    canvas.paste(piece, (round(x + (w-nw)/2), round(y + (h-nh)/2)))


def _illustrated(panel):
    arr = np.asarray(panel.resize((112, 112)), dtype=np.float32)
    gray = arr.mean(axis=2)
    chroma = np.ptp(arr, axis=2)
    nonbinary = np.mean((gray > 30) & (gray < 225))
    texture = np.mean(np.abs(np.diff(gray, axis=1)) > 9)
    colored = np.mean(chroma > 25)
    return (min(panel.size) >= 65 and texture > .024
            and (colored > .075 or nonbinary > .46) and gray.std() > 16)


def _shot_crop(panel, focus=None):
    """Reframe very tall art using the strongest nearby illustrated region."""
    if panel.height <= 1.55 * panel.width:
        return panel
    target = round(panel.width * 1.24)
    sample = np.asarray(panel.resize((80, min(360, panel.height))).convert("RGB"), dtype=np.int16)
    chroma = np.ptp(sample, axis=2)
    value = sample.mean(axis=2)
    contrast = np.abs(np.diff(value, axis=1)).mean(axis=1)
    scores = (chroma > 24).mean(axis=1) + .04 * contrast
    height = max(2, round(len(scores) * target / panel.height))
    windows = np.convolve(scores, np.ones(height) / height, mode="valid")
    anchor = {"face": .37, "action": .56, "environment": .50}.get(focus if isinstance(focus, str) else None, .47)
    center = (np.arange(len(windows)) + height / 2) / len(scores)
    top = min(panel.height - target, round(int(np.argmax(windows - .6 * abs(center - anchor))) * panel.height / len(scores)))
    return panel.crop((0, top, panel.width, top + target))


def _compose_directed(primary, partner, size, focus):
    """Build a color-matched, dark background and a deliberate foreground frame."""
    width, height = size
    main = _shot_crop(primary, focus)
    stain = ImageOps.fit(main, (240, 135)).filter(ImageFilter.GaussianBlur(13))
    stain = ImageEnhance.Brightness(ImageEnhance.Color(stain).enhance(1.12)).enhance(.60)
    canvas = Image.blend(stain.resize(size, SCALE), Image.new("RGB", size, "#161922"), .14)

    if main.width / main.height >= 1.55 and focus != "face":
        return ImageOps.fit(main, size, SCALE, centering=(.5, .48)), False

    pair = None
    if partner is not None and .60 <= main.width / main.height <= 1.25:
        prior = _shot_crop(partner)
        ratios = [prior.width/prior.height, main.width/main.height]
        if .60 <= ratios[0] <= 1.25 and min(ratios) / max(ratios) >= .60 and _illustrated(prior):
            pair = [prior, main]

    foreground = pair or [main]
    ratios = [panel.width / panel.height for panel in foreground]
    gap = max(12, round(width * .010)) if pair else 0
    fit_height = min(round(height * .95), int((width * .94 - gap) / sum(ratios)))
    widths = [round(fit_height * ratio) for ratio in ratios]
    x = (width - sum(widths) - gap) // 2
    y = (height - fit_height) // 2
    shadow = Image.new("L", size)
    draw = ImageDraw.Draw(shadow)
    shadow_x = x
    for pw in widths:
        draw.rectangle((shadow_x - 4, y + 2, shadow_x + pw + 4, y + fit_height + 8), fill=146)
        shadow_x += pw + gap
    canvas.paste((0, 0, 0), (0, 0, width, height), shadow.filter(ImageFilter.GaussianBlur(9)))
    for panel, pw in zip(foreground, widths):
        canvas.paste(panel.resize((pw, fit_height), SCALE), (x, y))
        x += pw + gap
    return canvas, bool(pair)


def _compose(regions, previous_panel=None, *, background="paper", layout="auto", size=None):
    width, height = size or (WIDTH, HEIGHT)
    main = regions[0][2]
    aspect = main.width / main.height
    companion = None
    if aspect < 1.45:
        peers = [p for p in regions[1:] if p[1] >= .18 and p[1] >= regions[0][1]*.38
                 and .25 < p[2].width / p[2].height < 2.5 and _illustrated(p[2])]
        if peers:
            pair = sorted([regions[0], peers[0]], key=lambda region: region[0])
            companion = [part[2] for part in pair]
        elif previous_panel is not None and .28 < aspect < 1.26 and _illustrated(previous_panel):
            companion = [previous_panel, main]
    if companion:
        ratios = [p.width/p.height for p in companion]
        if min(ratios) / sum(ratios) < .19 or sum(ratios) > 3.2:
            companion = None
    if layout == "vertical":
        companion = None

    canvas = Image.new("RGB", (width, height), "#f7f5f0")
    if background == "blur":
        # Blur at low resolution so manga lettering disappears into the matte.
        wash = ImageOps.fit(main, (320,180)).filter(ImageFilter.GaussianBlur(12))
        canvas = Image.blend(canvas, wash.resize(canvas.size, SCALE), .24)
    ink = ImageDraw.Draw(canvas)

    def place(panel, x, y, w, h):
        scale = min(w / panel.width, h / panel.height)
        pw, ph = round(panel.width * scale), round(panel.height * scale)
        left, top = round(x+(w-pw)/2), round(y+(h-ph)/2)
        ink.rectangle((left+3, top+4, left+pw+3, top+ph+4), fill="#d6d1c9")
        ink.rectangle((left-1, top-1, left+pw, top+ph), fill="#29272a")
        _place(canvas, panel, (x,y,w,h))

    if companion:
        ratios = [panel.width/panel.height for panel in companion]
        gutter = 18
        h = min(height*.91, (width*.93-gutter)/sum(ratios))
        widths = [max(1, round(h*r)) for r in ratios]
        x = (width-sum(widths)-gutter)/2
        for panel, w in zip(companion, widths):
            place(panel, x, (height-h)/2, w, h)
            x += w + gutter
    else:
        # Leave the panel edges inside the camera move, keeping even tightly
        # lettered art readable throughout the shot.
        inset = (.035 if layout == "vertical" else .045) if _illustrated(main) else .075
        place(main, width*inset, height*inset, width*(1-2*inset), height*(1-2*inset))
    used_previous = bool(companion and previous_panel is not None and companion[0] is previous_panel)
    return canvas, used_previous


def _clock(frames):
    seconds, millis = divmod(round(frames * 1000 / FPS), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{millis:03}"


def _motion(shot):
    mode = shot.get("motion", "hold")
    focus = shot.get("camera_focus")
    anchor = {"face": .36, "action": .58, "environment": .5}.get(focus, .48) if isinstance(focus, str) else .48
    return {
        "hold": ((1.0, 1.0), .5, (.5, .5)),
        "push": ((1.0, shot.get("zoom_end", 1.045)), .5, (anchor, anchor)),
        "pull": ((1.045, 1.0), .5, (anchor, anchor)),
        "drift": ((1.035, 1.035), .5, (.32, .64)),
        "pan": ((1.055, 1.055), .5, (anchor, anchor)),
        "scroll": ((1.12, 1.12), .5, (.14, .86)),
    }.get(mode, ((1.0, 1.0), .5, (.5, .5)))


def _encode(shot, path, directory, incoming=None, previous=None):
    width, height = shot.get("size", (WIDTH, HEIGHT))
    (start, end), x, (top, bottom) = _motion(shot)
    frames = shot["frames"]
    progress = f"on/{max(1, frames-1)}"
    ease = f"(0.5-0.5*cos(PI*({progress})))"
    zoom = f"{start}+({end}-{start})*{ease}"
    horizontal = f"(.18+.58*{ease})" if shot.get("motion") == "pan" else str(x)
    static = start == end == 1
    effects = ["fps=24"] if static else [
        f"format=yuv444p,scale={width*3}:{height*3}:flags=bicubic,"
        f"zoompan=z='{zoom}':x='(iw-iw/zoom)*{horizontal}':"
        f"y='(ih-ih/zoom)*({top}+({bottom}-{top})*{ease})':"
        f"d={frames}:s={width}x{height}:fps={FPS}"
    ]
    tilt = shot.get("tilt", 0)
    if tilt:
        settle = f"({tilt}*(1+cos(PI*min(on/{min(28, max(1, frames-1))},1)))/2)"
        effects.append(f"perspective=x0='-W*{settle}':y0='-H*.010':"
                       f"x1='W+W*{settle}':y1='-H*(.010+{settle})':"
                       f"x2='-W*{settle}':y2='H+H*.010':"
                       f"x3='W+W*{settle}':y3='H+H*(.010+{settle})':"
                       "sense=destination:eval=frame:interpolation=cubic")
    for direction in ("in", "out"):
        if count := shot.get(f"paper_{direction}", 0):
            offset = 0 if direction == "in" else frames-count
            effects.append(f"fade=t={direction}:s={offset}:n={count}:color=0xf7f5f0")
    effects.append("format=yuv420p")
    inputs = ["-loop", 1, "-framerate", FPS] if static else []
    source = [*inputs, "-i", directory / shot["plate"]]
    filters = ["-vf", ",".join(effects)]
    if incoming:
        name, duration = incoming
        source += ["-loop", 1, "-framerate", FPS, "-i", previous or directory/"previous.png"]
        graph = (f"[0:v]{','.join(effects)},trim=end_frame={frames},settb=1/{FPS},setpts=N,format=yuv444p[next];"
                 f"[1:v]trim=end_frame={frames},settb=1/{FPS},setpts=N,format=yuv444p[prev];"
                 f"[prev][next]xfade=transition={name}:duration={duration/FPS:.8f}:offset=0,format=yuv420p")
        filters = ["-filter_complex_threads", 1, "-filter_complex", graph]
    _run([*source, *filters, "-frames:v", frames,
          "-an", "-c:v", "libx264", "-threads", 2, "-preset", "veryfast", "-crf", 17,
          "-color_primaries", "bt709", "-colorspace", "bt709", "-color_trc", "bt709", path])


def _prop(node, key, value):
    ET.SubElement(node, "property", name=key).text = str(value)


def _shotcut(shots, dest, title, narrated=False):
    width, height = shots[0].get("size", (WIDTH, HEIGHT))
    total = sum(s["frames"] for s in shots)
    root = ET.Element("mlt", {"LC_NUMERIC": "C", "producer": "main_bin",
                              "title": "Shotcut project", "version": "7.0.0"})
    ET.SubElement(root, "profile", description=f"{height}p24", width=str(width), height=str(height),
                  progressive="1", sample_aspect_num="1", sample_aspect_den="1",
                  display_aspect_num="16", display_aspect_den="9", frame_rate_num=str(FPS),
                  frame_rate_den="1", colorspace="709")
    black = ET.SubElement(root, "producer", id="black", out=str(total-1))
    for key, value in [("resource", "0"), ("mlt_service", "color"), ("length", total)]:
        _prop(black, key, value)
    bg = ET.SubElement(root, "playlist", id="background")
    ET.SubElement(bg, "entry", {"producer": "black", "in": "0", "out": str(total-1)})
    for shot in shots:
        sid = f"shot{shot['index']}"
        end_frame = shot["frames"]-1
        producer = ET.SubElement(root, "producer", id=sid, out=str(end_frame))
        _prop(producer, "mlt_service", "qimage")
        _prop(producer, "resource", shot["plate"])
        _prop(producer, "eof", "pause")
        _prop(producer, "length", shot["frames"])
        _prop(producer, "shotcut:caption", shot["id"])
        if shot.get("motion_clip"):
            producer.find("./property[@name='mlt_service']").text = "avformat"
            producer.find("./property[@name='resource']").text = shot["motion_clip"]
            _prop(producer, "recap:plate", shot["plate"])
            continue
        animated = ET.SubElement(producer, "filter", out=str(end_frame))
        for key, value in [("mlt_service", "affine"), ("shotcut:filter", "affineSizePosition"),
                           ("transition.fill", 1), ("transition.distort", 0)]:
            _prop(animated, key, value)
        zooms, x, ys = _motion(shot)
        rects = []
        for frame, zoom, y in zip([0, end_frame], zooms, ys):
            w, h = round(width*zoom), round(height*zoom)
            rects.append(f"{frame}={round((width-w)*x)} {round((height-h)*y)} {w} {h} 1")
        _prop(animated, "transition.rect", ";".join(rects))
    binlist = ET.SubElement(root, "playlist", id="main_bin")
    _prop(binlist, "xml_retain", 1)
    for shot in shots:
        ET.SubElement(binlist, "entry", {"producer": f"shot{shot['index']}", "in":"0",
                                        "out":str(shot["frames"]-1)})
    track = ET.SubElement(root, "playlist", id="artwork")
    _prop(track, "shotcut:video", 1)
    _prop(track, "shotcut:name", "Comic artwork")
    for shot in shots:
        ET.SubElement(track, "entry", {"producer": f"shot{shot['index']}", "in":"0",
                                       "out":str(shot["frames"]-1)})
    if narrated:
        voice = ET.SubElement(root, "chain", id="voice", out=str(total-1))
        _prop(voice, "resource", "narration.wav")
        _prop(voice, "mlt_service", "avformat")
        _prop(voice, "length", total)
        audio = ET.SubElement(root, "playlist", id="narration")
        _prop(audio, "shotcut:audio", 1)
        _prop(audio, "shotcut:name", "Narration")
        ET.SubElement(audio, "entry", {"producer": "voice", "in": "0", "out": str(total-1)})
    tractor = ET.SubElement(root, "tractor", id="tractor", title=title, out=str(total-1))
    _prop(tractor, "shotcut", 1)
    markers = ET.SubElement(tractor, "properties", name="shotcut:markers")
    for i, shot in enumerate(s for s in shots if s["starts_beat"]):
        marker = ET.SubElement(markers, "properties", name=str(i))
        for key, val in [("text", f"{shot['chapter']} · {shot['line']}"),
                         ("start", _clock(shot["start"])), ("end", _clock(shot["start"])),
                         ("color", "#EAAF54")]:
            _prop(marker, key, val)
    ET.SubElement(tractor, "track", producer="background")
    if narrated:
        ET.SubElement(tractor, "track", producer="narration", hide="video")
    ET.SubElement(tractor, "track", producer="artwork")
    mix = ET.SubElement(tractor, "transition")
    for key, value in [("mlt_service","mix"), ("a_track",0), ("b_track",1),
                       ("always_active",1), ("sum",1)]:
        _prop(mix, key, value)
    ET.indent(root)
    ET.ElementTree(root).write(dest, encoding="utf-8", xml_declaration=True)


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def _contact_sheet(mp4, shots, dest, title):
    # Sample first, middle and last frames of every shot. This covers both
    # sides of every cut and catches encoder or concat mistakes in the MP4.
    thumb_w, thumb_h = 208, 117
    label_h, inset = 22, 8
    ncol = min(2, len(shots))
    group_w = thumb_w*3 + inset*2
    group_h = thumb_h + label_h + inset
    stride = thumb_h*thumb_w*3
    font = _font(12)
    # Bound both FFmpeg's expression depth and working memory on long videos.
    for page_start in range(0, len(shots), 60):
        page = shots[page_start:page_start+60]
        sheet = Image.new("RGB", (ncol*group_w, 47+math.ceil(len(page)/ncol)*group_h), "#1b1a20")
        draw = ImageDraw.Draw(sheet)
        draw.text((inset, 11), title, fill="#f7f2e8", font=_font(18))
        for batch_start in range(0, len(page), 10):
            batch = page[batch_start:batch_start+10]
            origin = batch[0]["start"]
            frames = [s["start"]-origin+p for s in batch for p in (0,s["frames"]//2,s["frames"]-1)]
            condition = "+".join(f"eq(n,{frame})" for frame in frames)
            # Seek just before the requested frame, so timestamp rounding cannot skip it.
            seek = max(0, (origin-.25)/FPS)
            raw = _run(["-ss",f"{seek:.8f}","-i",mp4,"-vf",f"select='{condition}',scale={thumb_w}:{thumb_h}",
                        "-frames:v", len(frames), "-fps_mode","vfr","-an","-pix_fmt","rgb24","-f","rawvideo","-"])
            if len(raw) != stride * len(frames):
                raise RuntimeError(f"Video QA found {len(raw)//stride} of {len(frames)} expected frames")
            for k, shot in enumerate(batch):
                i = batch_start+k
                x, y = (i%ncol)*group_w+inset, 47+(i//ncol)*group_h
                draw.text((x, y), f"{_clock(shot['start'])}   {shot['chapter']}   /   {shot['id']}",
                          font=font, fill="#ddd8ce")
                for j in range(3):
                    offset = (k*3+j)*stride
                    frame = Image.frombytes("RGB",(thumb_w,thumb_h),raw[offset:offset+stride])
                    sheet.paste(frame,(x+j*thumb_w,y+label_h))
        page_number = page_start//60+1
        page_path = dest if page_number == 1 else dest.with_name(f"{dest.stem}-{page_number:03}.jpg")
        sheet.save(page_path, quality=89)


def _credits(shots, manifest, path):
    sections = [manifest.get("title") or "Manhwa recap", "", "Comic artwork",
                str(manifest.get("credits") or "User-supplied chapter images."), "",
                "Timeline sources"]
    for shot in shots:
        sections.append(f"{_clock(shot['start'])}  {shot['chapter']} / {' + '.join(shot['pictured'])}  "
                        + ", ".join(map(str, shot["sources"])))
    path.write_text("\n".join(sections)+"\n", encoding="utf-8")


def _beat_pictures(beat, total_frames, sources, ordinal, ingest_dir, kinds, *, directed=False):
    sid = beat["id"]
    chapter, primary = sources[sid]
    if kinds.get(sid, "story") != "story":
        raise ValueError(f"Selected scene is not story content: {sid}")
    if primary.get("picture_ok") is False:
        raise ValueError(f"No complete illustrated panel for primary scene {sid}")
    pictures = [(primary, _scene_panels(primary, ingest_dir, beat.get("focus")))]
    selected = beat.get("panels") or [sid, beat.get("cutaway")]
    used = {primary.get("picture_key") or sid}
    minimum = 2.6 if beat.get("reveal_at") is not None or beat.get("panels") else (4 if directed else 5.5)
    for cut_id in dict.fromkeys(selected):
        if not cut_id or cut_id == sid or total_frames < round(minimum*FPS) or len(pictures) >= 3:
            continue
        if cut_id not in sources or cut_id == sid or sources[cut_id][0] is not chapter:
            raise ValueError(f"Cutaway {cut_id} must be a distinct scene in {chapter['name']}")
        if kinds.get(cut_id, "story") == "story":
            alternate = sources[cut_id][1]
            key = alternate.get("picture_key") or cut_id
            if alternate.get("picture_ok") is False or key in used:
                continue
            regions = _scene_panels(alternate, ingest_dir)
            eligible = alternate.get("picture_ok") or (not alternate.get("empty") and _illustrated(regions[0][2]))
            if eligible:
                pictures.append((alternate, regions))
                used.add(key)
    return sorted(pictures, key=lambda picture: ordinal[picture[0]["id"]])


def _ending(staging, plate, line, wpm, narrator, *, name="ending", subscribe=True):
    picture = Image.open(staging/plate).convert("RGB")
    canvas_width, canvas_height = picture.size
    picture = Image.blend(picture, Image.new("RGB", picture.size, "#1e2927"), .22)
    if subscribe:
        draw = ImageDraw.Draw(picture)
        font = _font(35)
        label = "Subscribe for more recaps"
        width = int(draw.textlength(label, font=font)) + 56
        left, bottom = (canvas_width-width)//2, canvas_height-40
        draw.rounded_rectangle((left, bottom-66, left+width, bottom), radius=22, fill="#1e2927")
        draw.text((canvas_width//2, bottom-33), label, font=font, fill="#fffdf4", anchor="mm")
    picture.save(staging/(name+".jpg"), quality=95, subsampling=0)
    inputs, audio = [], []
    seconds = max(7, seconds_for_line(line, wpm) + 1.6)
    if narrator:
        from .tts import RATE
        samples = narrator.speak(line)
        seconds = len(samples)/2/RATE + 1.6
        (staging/(name+".pcm")).write_bytes(bytes(RATE) + samples)
        inputs = ["-f", "s16le", "-ar", RATE, "-ac", 1, "-i", staging/(name+".pcm")]
        audio = ["-map", "1:a:0", "-af",
                 f"loudnorm=I=-16:TP=-1.5:LRA=10,aresample={RATE},apad", "-ac", 1, "-c:a", "aac", "-b:a", "96k"]
    frames = math.ceil(seconds * FPS)
    _run(["-loop", 1, "-framerate", FPS, "-i", staging/(name+".jpg"), *inputs, "-map", "0:v:0",
          *audio, "-vf", f"fade=out:s={frames-18}:n=17:color=0x1e2927,format=yuv420p",
          "-frames:v", frames, "-t", frames/FPS, "-c:v", "libx264", "-threads", 2,
          "-preset", "veryfast", "-crf", 17, "-color_primaries", "bt709", "-colorspace", "bt709",
          "-color_trc", "bt709", "-movflags", "+faststart", staging/(name+".mp4")])
    (staging/(name+".txt")).write_text(line+"\n", encoding="utf-8")


def render(manifest, ingest_dir, story, output, *, narrated=False):
    """Build recap.mp4, recap.mlt, editable art, visual QA, credits and VO cues."""
    from .progress import report as progress
    ingest_dir, output = Path(ingest_dir), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    prepare_pictures(manifest, ingest_dir)
    sources = {s["id"]: (chapter, s) for chapter in manifest["chapters"] for s in chapter["scenes"]}
    ids = [beat["id"] for beat in story["beats"]]
    if not ids or len(ids) != len(set(ids)) or any(sid not in sources for sid in ids):
        raise ValueError("Story beats must refer to distinct, existing scene IDs")
    ordinal = {sid:i for i, sid in enumerate(sources)}
    if ids != sorted(ids, key=ordinal.__getitem__):
        raise ValueError("Story beats must follow chapter and scene order")
    title = str(manifest.get("title") or "Manhwa recap")
    width, height = (1920,1080) if story.get("height") == 1080 else (WIDTH,HEIGHT)
    with tempfile.TemporaryDirectory(dir=output, prefix=".recap-render-") as tmp:
        staging = Path(tmp)
        (staging/"art").mkdir()
        shots, cues = [], []
        cursor = 0
        previous_order = -1
        kinds = manifest.get("picture_kinds", {})
        speech = {}
        narrator = None
        directed = story.get("direction") == "balanced"
        if narrated:
            from .tts import Narrator, RATE
            narrator = Narrator(output.parent / "cache" / "tts", story.get("wpm", 230))
            tempo_setting = story.get("narration_tempo", 1.0)
            warm = story.get("narration_warm_up", os.environ.get("RECAP_WARM_VOICE") == "1")
            # Store paths/sizes on disk, rather than retaining an entire feature in memory.
            for i, beat in enumerate(story["beats"]):
                progress("narrate",current=i,total=len(ids))
                line = beat["line"].strip()
                if i == 0 and warm:
                    try:
                        samples = narrator.speak(line, warm=True)
                    except (ValueError, OSError, ImportError) as exc:
                        print(f"Warm-up was discarded ({exc}). Regenerating the opening without it.", flush=True)
                        samples = narrator.speak(line)
                else:
                    samples = narrator.speak(line)
                raw = staging / f"speech-{i:04}.pcm"
                raw.write_bytes(samples)
                speech[beat["id"]] = (raw, len(samples)//2)
            if tempo_setting == "auto":
                words = sum(word_count(beat["line"]) for beat in story["beats"])
                spoken = sum(size for _, size in speech.values()) / RATE
                target = words * 60 / story["wpm"] - len(speech) * .14
                tempo = min(1.18, max(.72, spoken / target)) if target > 0 else 1.0
            else:
                tempo = float(tempo_setting)
            if not math.isfinite(tempo) or not .5 <= tempo <= 2:
                raise ValueError("Narration tempo must be between .5 and 2")
            if tempo != 1:
                for sid, (raw, _) in speech.items():
                    samples = _run(["-f", "s16le", "-ar", RATE, "-ac", 1, "-i", raw,
                                    "-af", f"atempo={tempo}", "-f", "s16le", "-"])
                    raw.write_bytes(samples)
                    speech[sid] = (raw, len(samples)//2)
        for beat in story["beats"]:
            sid, line = beat["id"], beat["line"].strip()
            if not line:
                raise ValueError(f"Missing voice-over line for {sid}")
            chapter, _ = sources[sid]
            seconds = float(beat.get("seconds", seconds_for_line(line, story.get("wpm", 230))))
            if narrated:
                seconds = (speech[sid][1] + round(.12 * RATE)) / RATE
            if not math.isfinite(seconds) or not .25 <= seconds <= 600:
                raise ValueError(f"Invalid shot duration for {sid}")
            beat_frames = max(3, math.ceil(seconds*FPS) if narrated else round(seconds*FPS))
            if narrated:
                speech[sid] = (*speech[sid], beat_frames)
            pictures = _beat_pictures(beat, beat_frames, sources, ordinal, ingest_dir, kinds, directed=directed)
            orders = [ordinal[scene["id"]] for scene, _ in pictures]
            if min(orders) <= previous_order:
                raise ValueError(f"Beat {sid} would revisit pictures from an earlier scene.")
            previous_order = max(orders)
            reaction_first = directed and len(pictures) == 2 and beat.get("picture_order") == "reaction-first"
            if reaction_first:
                pictures.reverse()
            shown_ids = [s["id"] for s, _ in pictures]
            cues.append([_clock(cursor), _clock(cursor+beat_frames), chapter["name"],
                         sid, line, " + ".join(shown_ids)])
            for part, (scene, regions) in enumerate(pictures):
                picture_id = scene["id"]
                # A reveal may retain the first cited panel at left so the
                # viewer reads from an established moment to a new one.
                first = pictures[part-1][1][0][2] if part and not reaction_first else None
                background = beat.get("background", "paper")
                layout = beat.get("layout", "auto")
                if directed:
                    plate, retained = _compose_directed(regions[0][2], first if layout != "vertical" else None,
                                                        (width, height), beat.get("camera_focus"))
                else:
                    plate, retained = _compose(regions, first, background=background, layout=layout, size=(width,height))
                if part == 0 and beat.get("orientation"):
                    label = str(beat["orientation"])
                    font = _font(24)
                    draw = ImageDraw.Draw(plate)
                    x, y = 26, height-52
                    right = min(width-20, x+int(draw.textlength(label, font=font))+24)
                    draw.rectangle((x,y,right,y+32), fill="#f7f5f0", outline="#c2b9aa")
                    draw.text((x+12,y+2),label,fill="#242222",font=font)
                i = len(shots)
                clean_id = re.sub(r"[^A-Za-z0-9_-]", "_", picture_id)[:64]
                fingerprint = hashlib.sha256(plate.tobytes()).hexdigest()[:10]
                plate_path = f"art/{i+1:03}-{clean_id}-{fingerprint}.jpg"
                plate.save(staging / plate_path, quality=94, subsampling=0)
                media = list(scene.get("picture_sources", scene.get("source_files", [scene["image"]])))
                pictured = [picture_id]
                if retained:
                    companion = pictures[part-1][0]
                    prior_sources = companion.get("picture_sources", companion.get("source_files",
                                                                                  [companion["image"]]))
                    media = list(prior_sources) + media
                    pictured.insert(0, companion["id"])
                reveal = beat.get("reveal_at")
                if isinstance(reveal, (float, int)) and math.isfinite(reveal):
                    split = round(beat_frames * min(.78, max(.22, reveal)))
                else:
                    split = beat_frames // 2
                nframes = beat_frames if len(pictures) == 1 else (split if part == 0 else beat_frames-split)
                if len(pictures) == 3:
                    nframes = beat_frames*(part+1)//3 - beat_frames*part//3
                main = regions[0][2]
                default_motion = "push" if part and not retained else "hold"
                motion = beat.get("reveal_motion" if part else "motion", default_motion)
                mood = beat.get("mood")
                if not part and motion == "hold" and mood == "discovery" and nframes >= 2 * FPS:
                    motion = "drift"
                if part and mood in ("quiet", "aftermath"):
                    motion = "hold"
                if motion == "scroll" and (retained or main.height <= main.width * 1.2):
                    motion = "hold"
                shot = {"id":picture_id, "index":i, "chapter":chapter["name"], "line":line,
                        "frames":nframes, "start":cursor, "plate":plate_path, "pictured":pictured, "size":(width,height),
                        "motion":motion, "camera_focus":beat.get("camera_focus"), "mood":mood,
                        "starts_beat":part == 0, "sources":list(dict.fromkeys(media))}
                if part == 0 and beat.get("orientation"):
                    shot["motion"] = "hold"
                if part == 0 and beat.get("tilt") is True and mood == "impact" and nframes >= 2 * FPS:
                    shot["tilt"] = .007
                if directed:
                    if not shots:
                        shot["motion"] = "hold"
                        shot.pop("tilt", None)
                    elif not retained and part == 0 and nframes >= 2 * FPS and mood in ("pressure", "impact"):
                        shot.update(motion="push", zoom_end=1.075)
                    shot["incoming"] = select_transition(shot, shots[-1] if shots else None, "cut", FPS)
                elif part == 0 and beat.get("transition") == "paper" and shots:
                    shot["paper_in"] = min(6,max(1,nframes//5))
                    shots[-1]["paper_out"] = min(5,max(1,shots[-1]["frames"]//5))
                shots.append(shot)
                cursor += nframes
        (staging/"motion").mkdir()
        groups = []
        for shot in shots:
            if not groups or not (shot.get("incoming") or (None,))[0]:
                groups.append([])
            groups[-1].append(shot)

        def encode_group(group):
            for shot in group:
                i = shot["index"]
                path = staging/f"clip-{i:04}.mp4"
                incoming = shot.get("incoming")
                if incoming and incoming[0]:
                    tail = staging/f"previous-{i:04}.png"
                    _run(["-sseof","-0.13","-i",staging/f"clip-{i-1:04}.mp4","-update",1,tail])
                    _encode(shot,path,staging,incoming,previous=tail)
                else:
                    _encode(shot,path,staging)
                if (incoming and incoming[0]) or any(shot.get(name) for name in ("tilt","paper_in","paper_out")):
                    clip = f"motion/{Path(shot['plate']).stem}.mp4"
                    shutil.copyfile(path,staging/clip)
                    shot["motion_clip"] = clip
            return len(group)

        count = 0
        workers = min(4,max(1,(os.cpu_count() or 2)//2))
        progress("render",current=0,total=len(shots))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future in as_completed(pool.submit(encode_group,group) for group in groups):
                count += future.result()
                progress("render",current=count,total=len(shots))
        # Supplying exact source durations avoids cumulative millisecond rounding
        # at clip boundaries in the concat demuxer.
        concat = staging/"clips.txt"
        concat.write_text("".join(f"file 'clip-{i:04}.mp4'\nduration {s['frames']/FPS:.9f}\n"
                                  for i, s in enumerate(shots)), encoding="ascii")
        mux = []
        if narrated:
            with wave.open(str(staging/"narration.wav"), "wb") as voice:
                voice.setparams((1,2,RATE,0,"NONE","not compressed"))
                for raw, samples, length in speech.values():
                    voice.writeframesraw(raw.read_bytes())
                    voice.writeframesraw(bytes(2*(length*RATE//FPS-samples)))
            if story.get("narration_level") or os.environ.get("RECAP_WARM_VOICE") == "1":
                cleaned = staging/"leveled.wav"
                last_sample = cursor*RATE//FPS
                _run(["-i", staging/"narration.wav", "-af",
                      f"loudnorm=I=-16:TP=-1.5:LRA=10,aresample={RATE},apad,atrim=end_sample={last_sample}",
                      "-ac", 1, "-c:a", "pcm_s16le", cleaned])
                cleaned.replace(staging/"narration.wav")
            mux = ["-i", staging/"narration.wav", "-map","1:a:0","-c:a","aac","-b:a","96k"]
        _run(["-f","concat","-safe","1","-i",concat, *mux, "-map","0:v:0","-c:v","copy",
              "-movflags","+faststart",staging/"recap.mp4"])
        intro,outro,subscribe = release_messages(story)
        if intro:
            _ending(staging,shots[0]["plate"],intro,story.get("wpm",200),narrator,name="intro",subscribe=False)
        if outro:
            _ending(staging,shots[-1]["plate"],outro,story.get("wpm",200),narrator,subscribe=subscribe)
        _shotcut(shots, staging/"recap.mlt", title, narrated)
        _contact_sheet(staging/"recap.mp4", shots, staging/"contact-sheet.jpg", title)
        _credits(shots, manifest, staging/"media-credits.txt")
        with (staging/"voiceover.csv").open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["Start", "End (exclusive)", "Episode", "Evidence ID", "Voice-over",
                             "Pictures in reading order"])
            writer.writerows(cues)
        (output/"art").mkdir(exist_ok=True)
        for art in (staging/"art").iterdir():
            art.replace(output/"art"/art.name)
        (output/"motion").mkdir(exist_ok=True)
        for motion in (staging/"motion").iterdir():
            motion.replace(output/"motion"/motion.name)
        for page in staging.glob("contact-sheet-*.jpg"):
            page.replace(output/page.name)
        for name in ("recap.mp4","recap.mlt","contact-sheet.jpg","voiceover.csv","media-credits.txt"):
            (staging/name).replace(output/name)
        for name in ("intro.mp4","intro.txt","ending.mp4","ending.txt"):
            if (staging/name).is_file():
                (staging/name).replace(output/name)
            else:
                (output/name).unlink(missing_ok=True)
        if narrated:
            (staging/"narration.wav").replace(output/"narration.wav")
    save_json(output/"render-timing.json", {"story_seconds":cursor/FPS,"frames":cursor,"height":height})
    return output/"recap.mp4"
