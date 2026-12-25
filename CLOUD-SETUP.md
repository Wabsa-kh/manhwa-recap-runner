# Separate Manhwa production

This version keeps the production code and dashboard public. Comic files, model output, run logs, and checkpoints go to the project's encrypted Drive folder. The dashboard reads queue and run summaries through Supabase Auth. The hosted page uses the same dashboard layout. It operates on the GitHub queue and leaves local account setup and video playback to the Windows app.

## Connect accounts

1. Open [Open Manhwa Dashboard.cmd](Open%20Manhwa%20Dashboard.cmd) on the production PC. Under **Hosted production**, click **Check hosted readiness**. Sign in to the GitHub CLI with a profile that can administer the Manhwa runner.
2. Use **Start Google sign-in** for Drive. Choose Primary, Account 2, or Account 3 to name the connection. If you choose another device, follow the official rclone command in the connection window. The helper creates a dedicated, encrypted Manhwa Studio directory and saves the configuration to the Manhwa Actions secret. An existing encrypted configuration can also be imported. Keep a private copy of that configuration.
3. For Colab, use **Start Google sign-in**. The Google account picker determines which account the selected slot actually uses. Remote sign-in uses Google's link and terminal prompt. You can alternatively import a Google user ADC JSON. The worker tries the configured accounts on startup problems and falls back to GitHub if startup is unavailable. Usage limits defer Colab. Colab is optional.
4. Reuse the existing Supabase project or create one if needed. Apply [001](supabase/migrations/001_production_runs.sql), [002](supabase/migrations/002_studio_tracking.sql), [003](supabase/migrations/003_drive_pin_and_video_settings.sql), and [004](supabase/migrations/004_operator_project_settings.sql) in order. On a shared project these migrations create a dedicated manhwa schema. Add manhwa to the existing exposed schemas in Settings → Data API; retain all existing schemas. Manga Studio’s studio_trial schema remains private. Create a dashboard user in Supabase Auth. Under **Production settings**, save the project URL and that user's UUID. Under **Install a connection**, save the Supabase server key and Gemini key. Open the hosted queue and sign in with the Supabase project URL, the publishable key and your user credentials.
5. Use **Default Drive remote** to choose a connected encrypted destination for newly claimed jobs. The primary profile is named “manhwa:” and the next profile is named “manhwa-2:”. Once migration 003 is applied, a claimed job stays assigned to its original remote. Retain every remote that still holds unfinished work. If upgrading a preexisting project, keep its old default until its jobs first resume on the migrated schema.

## First run and resume check

Sign in to the dashboard and queue a WeebCentral series. Start with one chapter. Dispatch **Manhwa production · Drive** with the GitHub backend. **Download chapters only** builds the source cache before adding the AI keys. It runs on GitHub with Drive and a queued project. A worker with no pending dashboard job can read a configured link from `recap.cloud.toml`. The worker restores the earlier checkpoint, then downloads, reads, writes, generates the voice-over, renders and assembles. It verifies encrypted media copies before publishing the completion checkpoint.

On Windows, launch **Open Manhwa Dashboard.cmd**. The local queue runs on this PC. Use **Usage → Production accounts → Connect hosted queue** to see and manage hosted projects inside the main dashboard. **Run now** dispatches GitHub through the local GitHub CLI sign-in. The hosted queue shows worker stages, chapters saved, and verified release receipts. Hold pauses the current GitHub worker at its next check and saves available work. A Colab job can finish its current session before the hold takes effect.

When WeebCentral returns an access challenge, use a legitimate local download. Copy the unpacked chapter folders to `manhwa:manhwa-production/queue/<queue-id>/source/`. For jobs configured in the TOML rather than the dashboard, use `manhwa:manhwa-production/state/source/`. This is also the fallback for Colab. The downloader uses the project's existing public WeebCentral adapter.

Run a second job and confirm it restores saved work without repeating accepted stages. Then run a short Colab smoke job with the separate Google authorization. Colab gets temporary input files and model credentials for the duration of that job. The GitHub worker keeps the Drive and Supabase credentials and handles the verified upload.

Set the Actions variable `MANHWA_PRODUCTION_ENABLED=1` to enable the daily schedule after those checks. Optionally set `MANHWA_BACKEND=colab`. Automatic mode uses Colab when available and otherwise uses GitHub. One worker owns a series checkpoint at a time.

The production writer targets 200 spoken words per minute. The worker warms Charon on the opening request and removes the lead-in only after Whisper verifies the first story words. If the cut is ambiguous, it regenerates the opening directly. It measures the generated speech to set the picture timing and normalizes the finished narration.

## Storage and cleanup

The GitHub worker also commits accepted volumes during the session. It uploads and checks the volume and continuity handoff before publishing the ledger that references them. Colab returns its checkpoint when the session finishes.

To enable private YouTube uploads, sign in as the intended channel owner and authorize a desktop OAuth client for YouTube upload and channel verification. Add the authorized-user JSON as `MANHWA_YOUTUBE_TOKEN_JSON`, put the channel ID in `MANHWA_YOUTUBE_CHANNEL_ID`, and set `MANHWA_YOUTUBE_ENABLED=1`. Set `MANHWA_UPLOAD_PARTS=1` to publish the verified chapter-range parts too. The worker verifies the channel, saves the resumable session on encrypted Drive, and records each video once YouTube has processed it privately. A later run checks the same receipt before uploading again. Story volumes have a separate closing clip. An individual part gets its own sign-off, and a completed compilation receives only the final closing clip.

Set `MANHWA_CLEAN_AFTER_UPLOAD=1` to move generated reading, ingest, and downloaded caches to Drive trash after the full private release is verified. Original mirrors, final videos, editable exports, and release receipts remain available.

The worker releases its Colab session and removes its temporary working directory after the job. Final videos and active checkpoint data stay on Drive. The Manga Explainer uses additional release receipts and asset ownership records before reclaiming render caches. This version keeps those caches until the new account completes the restore test and there is a verified release copy. Inspect existing storage with `rclone lsf --recursive manhwa:manhwa-production`. Production status is summarized in Supabase. Drive holds the resumable state.

[Google Colab CLI authentication](https://github.com/googlecolab/google-colab-cli/blob/main/docs/04_automation_and_utility.md) · [rclone encrypted remotes](https://rclone.org/crypt/) · [Supabase row-level security](https://supabase.com/docs/guides/database/postgres/row-level-security)

## Shared database activity

The Shared Supabase health workflow checks the Manhwa queue and run tables three times daily. It also checks that Manga Studio’s old trial schema remains outside the Data API. This sends real status queries without creating dummy work. Manga Studio’s live queue and daily workflow use their existing encrypted Drive checkpoint. Supabase can still pause low-activity free projects, so a successful check establishes availability at that time.


## Blomp S3 storage

Create a dedicated S3 key from [Blomp’s setup guide](https://www.blomp.com/apps/rclone/).
Save the key ID and secret in this repository's Actions secrets as
`MANHWA_BLOMP_ACCESS_KEY_ID` and `MANHWA_BLOMP_SECRET_ACCESS_KEY`.
Store the exact bucket name in the `MANHWA_BLOMP_BUCKET` Actions secret.
Supply a stable random `MANHWA_BLOMP_CRYPT_PASSWORD` as an Actions secret and
keep an offline copy. Changing the encryption password on an existing remote
makes old files unreadable. The worker encrypts files and filenames under
the dedicated `manhwa-studio` prefix.

Set `MANHWA_STORAGE_BACKEND=blomp` to use it for new hosted jobs. Existing
queued jobs with assigned storage retain their original remote. Dispatch
`production.yml` with `phase=smoke` to render the first chapter of Log Into
The Future in an isolated prefix, then restore it on a fresh runner and
validate the video, audio and SHA-256 receipts. The test never uploads to
YouTube. The optional `start_after_smoke` input launches the normal queue
only after that second check passes.

For Blomp, verification reads and compares decrypted file contents.
Drive-style Trash cleanup is disabled for this backend because an ordinary
S3 delete may be permanent.

Manhwa uses Gemini for image reading, script and continuity, and Charon narration. Hosted workers can use the Actions secret `MANHWA_GOOGLE_KEYS_JSON` containing a JSON array of Google API keys reserved for Manhwa. Use separate Google Cloud projects for each studio where strict quota isolation is required.
