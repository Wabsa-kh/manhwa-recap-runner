# Webtoon recap editor

Turn comic series links or local episodes into a source-linked English narration, a silent 16:9 picture edit and an editable Shotcut project. The worker runs on a CPU. NVIDIA hosts Nano Omni for visual reading and Ultra for story editing.

## Paste a link and run

Open `recap.toml` and paste one or more series URLs into `links`. On Windows double-click **Start Recap.cmd**. On first use, enter an NVIDIA key when prompted. The launcher can store it in Windows Credential Manager for later runs. A preconfigured `NVIDIA_API_KEY` takes priority. Use `Start Recap.cmd -Plan` to see the chapter and video budget first.

From a terminal with dependencies installed:

```sh
python -m recap series --config recap.toml --plan
python -m recap series --config recap.toml
```

The supplied config points to *The Advanced Player of the Tutorial Tower* and the five episodes already on this PC. Other series links use their online catalog. The WeebCentral adapter follows the public chapter list, reads pages from top to bottom and stages completed chapters locally. When the site challenges access, a configured local mirror can supply the same series. Ordered HTTPS image manifests are another supported source. Downloader adapters return the same ordered chapter structure, regardless of the number or height of the original pages.

The example sets **five chapters per session**, **2.5 minutes per video** and **230 spoken words per minute**, a 575-word target. Each run continues from its checkpoint. For a longer cut, increase `target_minutes`, the video's `max_chapters` and the narration density to match. At 230 WPM a ten-minute video needs roughly 2,300 words. The session and video limits are independent. A five-chapter session can bank reading for a longer planned video. Keep the output folder to resume across sessions.

## Run locally

Install Python 3.11 or newer, FFmpeg and FFprobe. Put the NVIDIA developer key in the environment variable `NVIDIA_API_KEY` of the process running the command.

```sh
python -m pip install -r requirements.txt
python -m recap run --source "path/to/Series" --out "runs/first-cut" --beats-per-chapter 5 --workers 4
```

The source can contain numbered episode folders and matching PDFs. The reader prefers the image folder where both exist. It also accepts a single chapter directory or PDF. Raster pages keep their native dimensions. Varying widths receive centered padding. PDF-only pages render at 800 pixels wide. Add `--chapters 1 2` to restrict a run to the first two episodes in natural file order.

## How the edit works

1. **Join the chapter.** Each episode becomes one lossless, vertically ordered TIFF. The reader measures gutters across the whole master. Windows meet without gaps and carry context on either side. Source coordinates and original filenames remain available for every window.
2. **Read downward.** The default `--reading native` sends full-width vertical windows in reading order. A compact `--reading index` mode uses labelled contact boards for the first pass. The second reading pass checks selected original-width windows in either mode.
3. **Track people and events.** Omni records an observed action, a supporting cue, visible art and uncertainty. Ultra builds an episode outline and a series cast with source IDs for introductions and alias links. It also marks flashbacks, reports and unresolved events.
4. **Check the important lettering.** The outline nominates up to eight critical source windows per chapter. Omni revisits those pages for names, counts, speakers and outcomes. The writer receives the updated observations, available pictures and earlier confirmed facts.
5. **Write, review and cut.** Ultra drafts spoken lines, then checks the draft against cited evidence. A beat can have a second cited picture for setup and payoff. The renderer paces the shot to the spoken line and exports silent H.264 video, editable pictures, camera moves, beat markers and voice-over timecodes.

The program caches validated responses by the model, settings, prompt and exact image payload. Rerun with the same output folder to resume. Changing the edit density or adding checked facts can reuse the reading pass. A shared request scheduler slows down when NVIDIA returns a rate limit.

## Work with the results

| File or folder | Use |
| --- | --- |
| `script.md` | Read the finished narration by chapter |
| `story.json` | Edit spoken lines, primary picture IDs and optional cutaways |
| `storyboard.html` | Read the chapter downward and jump to shots or evidence |
| `picture-decisions.md` | Check why the editor selected a picture and what supports the line |
| `outline.json`, `continuity.json` | Inspect character introductions, episode arcs and carried facts |
| `observations.json`, `native-checks.json`, `edit-review.json` | Compare the first read, close reads and script revisions |
| `ingest/scrolls/` | Open the full native chapter masters in a TIFF reader |
| `video/recap.mp4`, `video/recap.mlt`, `video/art/` | Play the cut or open it in Shotcut. Keep the project and its art directory together |
| `video/voiceover.csv`, `video/contact-sheet.jpg`, `video/media-credits.txt` | Record the narration, inspect shot boundaries and trace the source art |
| `metrics.json` | Inspect per-stage latency, cache reuse and provider-reported token counts for the last run |

To make an editorial correction before generating the script, pass `--editor-notes path/to/facts.json` or set `editor_notes` in your video's TOML settings. Each entry cites the panels you checked.

```json
[{"refs": ["c001-s003", "c001-s004"], "note": "The second speaker is proposing a wager. Its outcome is still open."}]
```

To change a line or swap pictures after the cut, edit `story.json` and run the local renderer. This uses the saved artwork and makes no model calls.

```sh
python -m recap render --out "runs/first-cut"
```

## GitHub runner

The included workflow accepts a series folder in a checkout or a private HTTPS ZIP URL stored as a secret. Pushes and pull requests run offline checks. The manual workflow runs the models and optionally retains the review package in a private repository. [Worker setup](.github/scripts/README.md)

The pilot uses the user's locally supplied comic. Source pages, run outputs and credentials belong outside version control. NVIDIA describes its hosted developer endpoints as free for prototyping. Its trial terms cover internal evaluation. [NVIDIA developer FAQ](https://docs.api.nvidia.com/nim/docs/product) · [API trial terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf)

## Design references

AniFlow's ordered panel evidence and scene narration informed the pipeline design. Recap Studio's slicing and timing checks informed the evaluation. This project implements its own reader, continuity tracking, rendering and workflow. [AniFlow](https://github.com/aashish254/Aniflow) · [Manhwa Recap Studio V3](https://github.com/zainrana558/manhwa-recap-studio-v3)
