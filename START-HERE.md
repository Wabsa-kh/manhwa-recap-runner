# Make a recap

Double-click **Open Manhwa Dashboard.cmd** to queue a WeebCentral link or a local chapter folder, see worker progress, pause or resume work, and play finished videos. The dashboard is served on this PC. Its queue survives a restart. Add a Gemini key in Audio to generate narration during that dashboard session. The hosted queue is available separately in the sidebar.

1. Open **recap.toml**. Paste your series URL into `links`. The example is already set up for the five episodes on this PC.
2. Double-click **Start Recap.cmd**. On first use, enter your NVIDIA key. You can save it in Windows Credential Manager. If the key was shared in a chat, replace it in NVIDIA's dashboard before saving it for regular use.
3. Find the joined movie and recording script in **runs/series/library/** under the series name. Each individual video, editable Shotcut project, timing sheet and credits are under **runs/series/videos/**. Keep the `art` folder beside the `.mlt` project. The MP4 is silent so you can record your own voice-over.

The launcher continues through the selected chapters automatically. It stores progress between sessions and waits for repeated temporary service limits up to `max_quota_wait_hours`. If that budget expires or the machine stops, reopen the same launcher with the same output folder. The reader reuses validated results. The current WeebCentral example uses the local mirror because this machine received an access challenge from the live site. The completed five-episode demo is registered in the local library, so reopening the launcher skips those episodes.

### Choose the length

In `[video]`, `wpm = 230` gives about 3.83 words per second. The default 2.5-minute video targets 575 words. For ten-minute volumes, use `target_minutes = 10`, `words_per_chapter = 230`, `max_chapters = 10` and about 12 beats per chapter. These are planning targets. Actual duration follows the finished narration. Set `last_chapter` for a bounded run. Roughly 200 chapters at five new chapters per session means about 40 sessions, which the Windows launcher can run back to back. The combined MP4 can span hours without asking the model to process hours of story at once.

### Use manga already on disk

Put the numbered image files in chapter folders under a series folder, or supply a PDF per chapter. From the project folder in PowerShell:

```powershell
python -m recap run --source "D:\Comics\My Series" --out "runs\my-series"
```

### Generate the voice-over

Set `GEMINI_API_KEY` in the environment and add `--narrate` to the command. For the existing demo, run `python -m recap render --out pilot --narrate`. Gemini 3.8 Flash TTS reads the script in Charon’s voice. The renderer measures each audio clip, retimes the panels, and saves a narrated MP4, a separate WAV and a Shotcut audio track.

If the generated voice reads faster than requested, set `narration_tempo` in `story.json` and render again. For example, `0.81` slows the existing recording while preserving pitch. The renderer reuses cached voice clips and updates the picture timing to match.

On GitHub, set `GEMINI_API_KEY` and `NVIDIA_API_KEY` as Actions secrets. The default manual run generates narration and processes successive sessions within the worker’s time limit. On a private repo it saves completed volumes and checkpoints, including cached audio for an unfinished volume. Supply the earlier run ID to resume a longer series.

### Adjust an edit

Open `storyboard.html` in a volume folder to compare narration and pictures with the chapter. Edit its `story.json` to change a line or select a different illustrated scene.

Use `motion` to hold on dialogue, push toward a detail, pull back to an overview or scroll down a tall panel. When a beat has a `cutaway`, `reveal_at` places the picture change at a fraction of the line's duration. For example, `0.4` shows the next picture 40 percent of the way through the beat. The timing sheet still gives you one cue per spoken beat.

Save the changes and run the renderer.

```powershell
python -m recap render --out "path\to\the\volume"
```

For terminal automation use `python -m recap series --config recap.toml --until-done --combine`. Omit the last two switches to process one budgeted session. Use `--plan` for a chapter and duration estimate.

### Extend later

| Addition | Starting point |
| --- | --- |
| Another download service | Add a source adapter in `recap/sources.py` that returns ordered chapters and pages. The supplied HTTPS manifest adapter can read an image catalog you already host. |
| Change the narration voice | Edit the final voice instructions in `recap/narration.py`. Sample timing and narration notes are in `pilot/reference-style.md`. |
| Adjust which artwork appears | `recap/pictures.py` selects whole illustrated panels from the stitched master. `recap/render.py` controls framing and pacing. |
| Add recorded audio or publishing | Start from the final MP4 and `voiceover.csv`. A future uploader can run after the local library writes its completion receipt. YouTube account linking and publishing are future additions. |
| Run on GitHub | Follow `.github/scripts/README.md`. The workflow stores private artifacts and can restore checkpoints from an earlier run. |
