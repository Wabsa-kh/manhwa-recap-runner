# Make a recap

Double-click **Open Manhwa Dashboard.cmd**. The sidebar matches Manga Studio: **Overview** for active workers, **Library** for projects and chapter progress, **Activity** for queue controls and logs, and **Usage** for accounts and model receipts. Choose **Add manhwa**, paste a WeebCentral URL or pick a local folder, and set the part duration and release format. Leave the last chapter blank to process the whole available catalog.

Add an NVIDIA key for reading and writing and a Gemini key for narration under **Local connections**. Use **Remember on this PC** to keep them in Windows Credential Manager. The local and hosted connection settings are separate.

For unattended production, use **Hosted production** and follow [Cloud setup](CLOUD-SETUP.md). Queue the series in the hosted dashboard. After a verified first run, enable the daily worker. Local jobs need this PC. Hosted jobs run in GitHub or Colab with checkpoints saved on encrypted Drive.

New projects render at 1080p. A resumed project's existing output resolution is preserved so its parts can be joined. The target duration is an estimate. The planner groups whole chapters based on observed script density and renders against actual Charon audio. The intro, previous-part recap, outro, subscribe message, and credits are optional additions. Full compilations use the first intro and final sign-off, with a continuous story between them. **Download chapters only** in hosted production gathers sources independently of the AI models.

### Story and picture choices

The reader preserves a chapter as one vertical strip and checks names, speakers and turning points against original-width artwork. The writer starts with a clear situation and a change. A simple opening like “One day” works when the source supports it. Give major turns more room, move quickly through connective action, and close on the last confirmed event. A cited continuity handoff carries interrupted events and confirmed outcomes across parts, so a later flashback can reveal the missing event at the original point in the story. The subscribe message is a separate video element.

The edit starts with a steady hold. The motion engine chooses transitions sparingly, with a normal cut for close action, a dissolve for a real change of scene, and a downward move when following a tall panel. Use the beat’s transition field for direct control. The presets live in recap/transitions.py.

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
| Add recorded audio or publishing | Start from the final MP4 and `voiceover.csv`. Hosted private YouTube publishing uses the verified completed assembly. See Cloud setup. |
| Run on GitHub | Follow `.github/scripts/README.md`. The workflow stores private artifacts and can restore checkpoints from an earlier run. |
