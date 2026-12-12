# Separate Manhwa production

This version keeps the production code and dashboard public. Comic files, model output, run logs, and checkpoints go to the project's encrypted Drive folder. The dashboard reads queue and run summaries through Supabase Auth.

## Connect accounts

1. Sign in with the new GitHub profile. Create its public repository from the clean source package. Enable **Settings → Pages → Source → GitHub Actions**. Run **Publish dashboard** once to host the dashboard.
2. Create a new Supabase project. Apply [the migration](supabase/migrations/001_production_runs.sql) in SQL Editor and create your dashboard user in Authentication. Set Actions variables `MANHWA_SUPABASE_URL` and `MANHWA_SUPABASE_OWNER_ID` to the project URL and that user's UUID. Add the project's server secret as the Actions secret `MANHWA_SUPABASE_SECRET`. Use the project's publishable key and your user login in the dashboard.
3. Authorize a new Google Drive account with rclone. Scope the Drive remote to a project folder. Add an rclone `crypt` remote named `manhwa` backed by that folder. Add the dedicated config file contents as the Actions secret `MANHWA_RCLONE_CONFIG`. To use a different crypt remote name, set `MANHWA_DRIVE_REMOTE` to its name with the trailing colon. Keep a secure copy of the config so you can recover the encrypted files.
4. Add `NVIDIA_API_KEY` and `GEMINI_API_KEY` when you want to run the model stages. For Colab, authorize the intended Google account on Linux using the Colab and userinfo scopes in the official CLI guide. Add that new Application Default Credentials JSON as the Actions secret `MANHWA_COLAB_ADC`. GitHub's worker option requires no Colab authorization.

## First run and resume check

Sign in to the dashboard and queue a WeebCentral series. Start with one chapter. Dispatch **Manhwa production · Drive** with the GitHub backend. A worker with no pending dashboard job can read a configured link from `recap.cloud.toml`. The worker restores the earlier checkpoint, then downloads, reads, writes, generates the voice-over, renders and assembles. It verifies encrypted media copies before publishing the completion checkpoint.

When WeebCentral returns an access challenge, use a legitimate local download. Copy the unpacked chapter folders to `manhwa:manhwa-production/queue/<queue-id>/source/`. For jobs configured in the TOML rather than the dashboard, use `manhwa:manhwa-production/state/source/`. This is also the fallback for Colab. The downloader uses the project's existing public WeebCentral adapter.

Run a second job and confirm it restores saved work without repeating accepted stages. Then run a short Colab smoke job with the separate Google authorization. Colab gets temporary input files and model credentials for the duration of that job. The GitHub worker keeps the Drive and Supabase credentials and handles the verified upload.

Set the Actions variable `MANHWA_PRODUCTION_ENABLED=1` to enable the daily schedule after those checks. Optionally set `MANHWA_BACKEND=colab`. Jobs run one at a time.

The production writer targets 200 spoken words per minute. The worker warms Charon on the opening request and removes the lead-in only after Whisper verifies the first story words. If the cut is ambiguous, it regenerates the opening directly. It measures the generated speech to set the picture timing and normalizes the finished narration.

## Storage and cleanup

The worker releases its Colab session and removes its temporary working directory after the job. Final videos and active checkpoint data stay on Drive. The Manga Explainer uses additional release receipts and asset ownership records before reclaiming render caches. This version keeps those caches until the new account completes the restore test and there is a verified release copy. Inspect existing storage with `rclone lsf --recursive manhwa:manhwa-production`. Production status is summarized in Supabase. Drive holds the resumable state.

[Google Colab CLI authentication](https://github.com/googlecolab/google-colab-cli/blob/main/docs/04_automation_and_utility.md) · [rclone encrypted remotes](https://rclone.org/crypt/) · [Supabase row-level security](https://supabase.com/docs/guides/database/postgres/row-level-security)
