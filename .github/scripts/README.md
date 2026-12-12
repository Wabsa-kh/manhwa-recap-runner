# Running a series from a link

Set the `GEMINI_API_KEY` Actions secret for spoken narration. The manual workflow defaults to Charon narration and continues through successive config sessions within the worker's time limit. Completed videos and resumable checkpoints are available as private artifacts. Picture timing follows the synthesized length of each beat.

Edit the `links` list in the top-level `recap.toml`. Paths inside that file are relative to it. The bundled example uses five existing local episodes if the matching mirror is present. To read the full online catalogue for this title, remove `last_chapter = 5` and set `prefer_local = false`. A new link uses its online catalogue automatically.

```sh
python -m recap series --config recap.toml --plan
python -m recap series --config recap.toml
```

The plan lists the chapter range and target word count. The second command downloads only the chapters it needs, reads them and builds the edit. Rerun that same command for the next session. Completed volumes are recorded in `runs/series/checkpoint/`; each volume's files live under `runs/series/videos/`. Remove neither folder while the series is in progress. An explicit `--out path` lets you start a separate edition.

**Choosing a session and a video length**

- `session.max_chapters` limits newly read chapters per invocation across all links. `max_minutes` is a soft limit checked before starting another group. A group already running finishes and saves its work.
- `video.target_minutes` × `video.wpm` sets the intended script size. The example targets 575 words or 2½ minutes at 230 WPM. Rendered duration follows the actual script.
- `video.words_per_chapter` is the first planning estimate. Later sessions use the actual word counts from the last three finished videos. `video.max_chapters` bounds a single video. A short final volume receives a proportionate word budget.
- Sessions and finished videos can span different chapter ranges. For example, set the session limit to 3, the video limit to 6 and the word target to roughly six chapters. The first invocation caches the first three chapters. The second invocation reads the rest and writes one script across all six.
- A 200-chapter catalogue at five new chapters per session takes at least 40 sessions. The number of finished videos depends on the chapter density, selected duration and video cap. `last-session.json` records episode counts and measured time for planning future runs.
- Per-title settings belong in `[source."THE-FULL-URL"]`, including `first_chapter`, `last_chapter`, `download_workers` and `local_mirror`. An optional `[source."THE-FULL-URL".video]` table overrides the playback settings for that title. For checked editorial facts, set `video.editor_notes` to a local JSON file with `note` and `refs` fields.

**Running this config on a GitHub worker**

Use a private repo and place `NVIDIA_API_KEY` in its Actions secrets. Commit the code and edited TOML config. Open **Actions → Manhwa recap → Run workflow**, select **config**, and enable **Keep the video, project, and review files for download**. The runner reads online sources or a checked-out local adapter path. A Windows-only mirror path is ignored when absent on the worker. Its minutes and chapter settings come from the TOML.

For the next invocation, enter the previous manual run's numeric ID under **Previous private config run ID**. That restores the chapter receipts, verified continuity handoffs and unfinished volume's model cache. Restoring a checkpoint can require downloading source pages again. Existing completed videos remain downloadable from the runs that created them. The checkpoint and completed video artifacts have seven-day retention. A fresh runner with no previous ID starts from the first selected chapter.

## Running an existing folder or archive on GitHub Actions

The workflow uses a Linux runner for image preparation and video encoding. NVIDIA hosts both models. Pushes and pull requests run offline checks with synthetic images. A manual run on the default branch also reads the supplied chapters and renders the video.

1. Put this project in a private GitHub repository with Actions enabled.
2. Under **Settings → Secrets and variables → Actions**, set the repository secret `NVIDIA_API_KEY` to your NVIDIA developer API key.
3. Choose one source. For **archive**, store a direct, short-lived HTTPS link to the ZIP in the repository secret `RECAP_SOURCE_URL`. For **checkout**, place the series under `data/` in the private repository checkout.
4. Open **Actions → Manhwa recap → Run workflow** on the default branch. Choose the source, and enter a series subfolder if the base contains multiple titles. Start with five story beats per chapter and two reading workers.
5. Select **Keep the video, project, and review files for download in a private repo** to receive the result. Download the artifact from the completed run and extract the entire package before opening the Shotcut project. GitHub keeps it for three days, subject to repository settings.

For the vertical chapter reader and the lossless full-chapter TIFFs, also enable **Also download the chapter reader, working images and lossless chapter strips**. Extract the separate chapter-reader artifact to a folder and open its HTML file there.

A source ZIP can look like this.

```text
My Series/
  .metadata.json
  Episode 1/
    001.png
    002.png
  Episode 2.pdf
```

The series subfolder is relative to `data/` or to the ZIP root. The worker recognizes a single wrapper directory automatically. For a ZIP with several titles, give the exact path, such as `Comics/My Series`. The ZIP limit is 1 GiB compressed, 3 GiB expanded, and 20,000 entries. The signed link must stay valid through the download. Place it in the secret field, which keeps its query parameters out of dispatch inputs and job logs.

In a public repository the render can run from the default branch, but the workflow skips artifact upload. In a private repository, standard repository readers can download an enabled artifact. With download disabled, GitHub discards the job's video and working files when the runner ends. A fresh dispatch starts a new job with an empty model cache.
