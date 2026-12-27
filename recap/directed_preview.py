"""Render a shot-by-shot editorial plan against the saved native chapter assets."""

import argparse
import csv
import json
import math
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from .render import FPS, SCALE, _clock, _encode, _font, _run
from .tts import RATE, Narrator


SIZE = (1920, 1080)


def still(shot, scenes, root):
    scene = scenes[shot["source"]]
    relative = scene.get("picture_path") if shot.get("asset") == "panel" else scene["image"]
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Shot art must stay inside the restored chapter.")
    with Image.open(path) as image:
        panel = image.convert("RGB")
    if "crop" in shot:
        x0, y0, x1, y1 = shot["crop"]
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError("Use proportionate shot crop coordinates inside the source.")
        panel = panel.crop(tuple(round(a * b) for a, b in zip((x0, y0, x1, y1), (*panel.size, *panel.size))))
    return panel


def plate(shot, scenes, source):
    panel = still(shot, scenes, source)
    background = ImageOps.fit(panel, (240, 135)).filter(ImageFilter.GaussianBlur(15))
    canvas = ImageEnhance.Brightness(background.resize(SIZE, SCALE)).enhance(.54)
    if shot.get("layout") == "fill":
        canvas = ImageOps.fit(panel, SIZE, SCALE, centering=tuple(shot.get("center", (.5, .5))))
    else:
        fit = ImageOps.contain(panel, (1824, 1028), SCALE)
        x, y = (SIZE[0] - fit.width) // 2, (SIZE[1] - fit.height) // 2
        shade = Image.new("L", SIZE)
        ImageDraw.Draw(shade).rectangle((x - 8, y, x + fit.width + 8, y + fit.height + 10), fill=152)
        canvas.paste((0, 0, 0), (0, 0, *SIZE), shade.filter(ImageFilter.GaussianBlur(10)))
        canvas.paste(fit, (x, y))
    if title := shot.get("title"):
        draw = ImageDraw.Draw(canvas)
        font = _font(43)
        x, y = 82, 902
        width = round(draw.textlength(title, font=font)) + 52
        draw.rounded_rectangle((x, y, x + width, y + 70), radius=5, fill="#151a21")
        draw.rectangle((x, y, x + 5, y + 70), fill="#73b8c8")
        draw.text((x + 24, y + 10), title, font=font, fill="#f3f3eb")
    return canvas


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chapter", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    ingest = (args.chapter / "ingest").resolve()
    manifest = json.loads((ingest / "manifest.json").read_text(encoding="utf-8"))
    scenes = {row["id"]: row for chapter in manifest["chapters"] for row in chapter["scenes"]}
    cues = json.loads(args.plan.read_text(encoding="utf-8"))
    narrator = Narrator(out / "voice-cache", 197)
    with ThreadPoolExecutor(max_workers=3) as pool:
        wavs = list(pool.map(lambda cue: narrator.speak(cue["line"]), cues))
    shots = []
    offset = 0
    with wave.open(str(out / "narration.wav"), "wb") as voice, (out / "shots.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        voice.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        csv_file = csv.writer(file)
        csv_file.writerow(("In", "Out", "Words", "Evidence", "Visual purpose"))
        for index, (cue, pcm) in enumerate(zip(cues, wavs)):
            pause = cue.get("pause", .15)
            frames = math.ceil(((len(pcm) / (2 * RATE)) + pause) * FPS)
            voice.writeframesraw(pcm + bytes(2 * (frames * RATE // FPS) - len(pcm)))
            weights = [shot.get("weight", 1) for shot in cue["shots"]]
            elapsed = 0
            end = 0
            for shot, weight in zip(cue["shots"], weights):
                elapsed += weight
                start, end = end, round(frames * elapsed / sum(weights))
                if end - start < 6:
                    raise ValueError(f"Visual beat {index + 1} is too short.")
                art = out / f"plate-{len(shots):03}.jpg"
                plate(shot, scenes, ingest).save(art, quality=95, subsampling=0)
                shots.append({**shot, "plate": art.name, "frames": end - start,
                              "size": SIZE, "zoom_end": shot.get("zoom_end", 1.055)})
                csv_file.writerow((_clock(offset + start), _clock(offset + end), cue["line"],
                                   shot["source"], shot["purpose"]))
            offset += frames
    paths = [out / f"shot-{i:03}.mp4" for i in range(len(shots))]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda pair: _encode(pair[0], pair[1], out), zip(shots, paths)))
    playlist = out / "shots.ffconcat"
    playlist.write_text("".join(f"file '{path.name}'\n" for path in paths), encoding="ascii")
    _run(("-f", "concat", "-safe", "1", "-i", playlist, "-i", out / "narration.wav",
          "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", "loudnorm=I=-16:TP=-1.5:LRA=10",
          "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out / "preview.mp4"))
    print(f"{len(shots)} planned shots. Preview: {out / 'preview.mp4'}")


if __name__ == "__main__":
    main()
