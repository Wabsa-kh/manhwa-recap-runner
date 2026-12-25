#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ "${BACKEND:-auto}" =~ ^(auto|github|colab)$ ]]
[[ "${PHASE:-production}" =~ ^(production|download|smoke)$ ]]
if [[ "${PHASE:-production}" != download ]]; then
    [[ -n "${MANHWA_GOOGLE_KEYS_JSON:-}${GEMINI_API_KEY:-}" ]] || { echo "Connect Google model credentials."; exit 2; }
fi
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export RCLONE_CONFIG="$scratch/drive.conf"
python .github/scripts/configure_storage.py "$RCLONE_CONFIG"
unset RCLONE_CONFIG_CONTENT BLOMP_ACCESS_KEY_ID BLOMP_SECRET_ACCESS_KEY BLOMP_CRYPT_PASSWORD
if [[ "${STORAGE_BACKEND:-drive}" == blomp ]]; then
    export DRIVE_REMOTE=manhwa-blomp:
fi
base="${DRIVE_REMOTE%/}"
[[ "$base" =~ ^[A-Za-z0-9_-]+:$ ]]
rclone config dump | python -c 'import json,sys; config=json.load(sys.stdin); sys.exit(0 if config.get(sys.argv[1],{}).get("type")=="crypt" else "Production requires a dedicated rclone crypt remote.")' "${base%:}"
state="${base}manhwa-production/state"
prod="$scratch/job"
mkdir -p "$prod/output" "$prod/data/cloud-source"
export RECAP_PROGRESS_FILE="$prod/output/.production-progress.json"
session=""
reported=0
finish() {
    local rc=$?
    if [[ -n "$session" ]]; then
        timeout 45s colab --auth adc stop -s "$session" >/dev/null 2>&1 || true
    fi
    if [[ -n "${QUEUE_ID:-}" && "$reported" == 0 ]]; then
        python .github/scripts/production_status.py paused "$prod/output" || true
    fi
    rm -rf -- "$scratch"
    return "$rc"
}
trap finish EXIT
cp -R recap requirements.txt "$prod/"
cp recap.cloud.toml "$prod/recap.toml"
smoke=0
if [[ "${PHASE:-production}" == smoke ]]; then
    smoke=1
    export PHASE=production BACKEND=github MANHWA_YOUTUBE_ENABLED=0
    unset SUPABASE_URL SUPABASE_SECRET_KEY SUPABASE_OWNER_ID
    [[ "$base" == manhwa-blomp: && "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]]
    state="${base}manhwa-production/smoke/$GITHUB_RUN_ID"
    python .github/scripts/blomp_smoke.py config "$prod/recap.toml"
    QUEUE_ID=""
else
    QUEUE_ID=$(python .github/scripts/production_status.py claim "$prod/recap.toml")
fi
export QUEUE_ID
if [[ -n "$QUEUE_ID" ]]; then
    [[ "$QUEUE_ID" =~ ^[a-f0-9-]{36}$ ]]
    if [[ -f "$prod/storage-remote" ]]; then
        base=$(cat "$prod/storage-remote")
        [[ "$base" =~ ^[A-Za-z0-9_-]+:$ ]]
        rclone config dump | python -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get(sys.argv[1],{}).get("type")=="crypt" else "Restore the configured encrypted Drive to resume this project.")' "${base%:}"
    fi
    state="${base}manhwa-production/queue/$QUEUE_ID"
elif grep -Fq 'example.org/replace-with-your-series' "$prod/recap.toml"; then
    echo "No queued series. Configure a source or queue one from the dashboard."
    exit 0
fi

storage_check=(cryptcheck)
if [[ "$base" == manhwa-blomp: ]]; then
    export MANHWA_VERIFY_DOWNLOAD=1
    storage_check=(check --download)
fi

# Keep the source and worker state in different folders.
# Optional mirror: an ordered chapter folder under manhwa-production/source.
rclone mkdir "$state/source"
rclone mkdir "$state/output"
if [[ "$smoke" == 1 ]]; then
    mirror="${base}manhwa-production/smoke-source/log-into-the-future"
    rclone mkdir "$mirror"
    rclone copy "$mirror" "$prod/data/cloud-source"
    if [[ -z "$(find "$prod/data/cloud-source" -type f -print -quit)" ]]; then
        python .github/scripts/blomp_smoke.py fetch "$prod/data/cloud-source"
        rclone copy "$prod/data/cloud-source" "$mirror"
        rclone "${storage_check[@]}" "$prod/data/cloud-source" "$mirror" --one-way
    fi
fi
rclone copy "$state/source" "$prod/data/cloud-source"
if [[ -z "$(find "$prod/data/cloud-source" -type f -print -quit)" ]]; then
    rmdir "$prod/data/cloud-source"
fi
rclone copy "$state/output" "$prod/output"
if [[ "$smoke" == 1 && -n "${RESUME_SMOKE_RUN:-}" ]]; then
    [[ "$RESUME_SMOKE_RUN" =~ ^[0-9]+$ && "$RESUME_SMOKE_RUN" != "$GITHUB_RUN_ID" ]]
    prior="${base}manhwa-production/smoke/$RESUME_SMOKE_RUN"
    for path in "$prior" "$prior-1"; do
        rclone copy "$path/output" "$prod/output" --ignore-existing
    done
    rm -f -- "$prod/output/smoke-verification.json"
    # Pre-fingerprint tests recorded ephemeral runner paths. The smoke config
    # always selects Chapter 1, and requests still verify their cached inputs.
    python - "$prod/output/checkpoint" <<'PY'
import json
from pathlib import Path
import sys

for active in Path(sys.argv[1]).glob("*/active-volume.json"):
    record = json.loads(active.read_text(encoding="utf8"))
    if any(row.get("url", "").startswith("file:") for row in record.get("chapters", [])):
        active.unlink()
PY
    echo "Restored available work from the earlier chapter test."
fi
python .github/scripts/production_status.py running

status=0
ran_colab=0
cache_filter=(--exclude '/sources/*/sources/*/selections/**' --exclude '**/.recap-render-*/**'
              --exclude '**/.series-running' --exclude '**/.running' --exclude '**/*.tmp')
if [[ "${PHASE:-production}" == download ]]; then
    export BACKEND=github
    (cd "$prod" && timeout 100m python -m recap series --config recap.toml --out output --download-only) \
        >"$scratch/worker.log" 2>&1 || status=$?
elif [[ "$BACKEND" != github && -n "${COLAB_ADC_JSON:-}${COLAB_ADC_JSON_2:-}${COLAB_ADC_JSON_3:-}" ]]; then
    python -m pip install 'google-colab-cli==0.8.0'
    export GOOGLE_APPLICATION_CREDENTIALS="$scratch/colab-adc.json"
    for slot in primary 2 3; do
        credential="COLAB_ADC_JSON"
        if [[ "$slot" != primary ]]; then credential+="_$slot"; fi
        if [[ -z "${!credential:-}" ]]; then continue; fi
        printf '%s' "${!credential}" > "$GOOGLE_APPLICATION_CREDENTIALS"
        candidate="manhwa-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}-$slot"
        if timeout 100s colab --auth adc new -s "$candidate" >"$scratch/start.log" 2>&1; then
            session="$candidate"
            echo "Colab started using connection slot $slot."
            break
        fi
        timeout 30s colab --auth adc stop -s "$candidate" >/dev/null 2>&1 || true
        echo "Colab startup failed for slot $slot."
        if grep -Eiq 'quota|rate.?limit|resource.exhausted|(^|[^0-9])429([^0-9]|$)' "$scratch/start.log"; then
            echo "Colab reported a usage limit. Deferring Colab and using the GitHub worker."
            break
        fi
    done
    unset COLAB_ADC_JSON COLAB_ADC_JSON_2 COLAB_ADC_JSON_3
    if [[ -n "$session" ]]; then
        export BACKEND=colab
        ran_colab=1
        tar --exclude='__pycache__' --exclude='selections' -cf "$scratch/job.tar" -C "$prod" .
        python -c 'import json,os,sys; json.dump({k:os.environ.get(k,"") for k in ("MANHWA_GOOGLE_KEYS_JSON","GEMINI_API_KEY")},sys.stdout)' > "$scratch/model.json"
        colab --auth adc upload -s "$session" "$scratch/job.tar" /content/manhwa-job.tar
        colab --auth adc upload -s "$session" "$scratch/model.json" /content/manhwa-model.json
        timeout 218m colab --auth adc exec -s "$session" -f .github/scripts/colab_production.py >"$scratch/worker.log" 2>&1 || status=$?
        if colab --auth adc download -s "$session" /content/manhwa-output.tar "$scratch/output.tar"; then
            python -c 'import sys,tarfile; f=tarfile.open(sys.argv[1]); f.extractall(sys.argv[2],filter="data")' "$scratch/output.tar" "$prod"
            status=$(cat "$prod/worker-status")
            [[ "$status" =~ ^[0-9]+$ ]]
        else
            echo "Colab returned no recoverable output. The previous storage checkpoint is intact."
            status=75
        fi
        timeout 45s colab --auth adc stop -s "$session" >/dev/null 2>&1 || true
        session=""
    fi
fi
if [[ "${PHASE:-production}" == production && "$ran_colab" == 0 ]]; then
    export BACKEND=github
    worker_window=235m
    if [[ "$smoke" == 1 ]]; then worker_window=45m; fi
    (cd "$prod" && exec timeout --kill-after=30s "$worker_window" python -m recap series --config recap.toml --out output --until-done --narrate --combine) >"$scratch/worker.log" 2>&1 &
    job=$!
    (
        previous=""
        while kill -0 "$job" 2>/dev/null; do
            python .github/scripts/production_status.py heartbeat "$prod/output"
            progress=$(python - <<'PY'
import os
from recap.progress import read, STAGES

snapshot = read(os.environ["RECAP_PROGRESS_FILE"])
stage = snapshot.get("stage")
if stage in STAGES:
    detail = snapshot.get("stages", {}).get(stage, {})
    current, total = detail.get("current"), detail.get("total")
    counts = f" ({current}/{total})" if type(current) is int and type(total) is int else ""
    print(f"Production stage: {stage}{counts}")
events = snapshot.get("events", [])
if events:
    print(events[-1]["message"])
PY
)
            if [[ -n "$progress" && "$progress" != "$previous" ]]; then
                printf '%s\n' "$progress"
                previous="$progress"
            fi
            if [[ "$(python .github/scripts/production_status.py held)" == yes ]]; then
                kill -TERM "$job" 2>/dev/null || true
                break
            fi
            sleep 30
        done
    ) &
    monitor=$!
    (
        while kill -0 "$job" 2>/dev/null; do
            python -m recap.checkpoint "$prod/output" "$state/output" "$scratch/accepted-checkpoint" || true
            for check in {1..18}; do
                kill -0 "$job" 2>/dev/null || exit 0
                sleep 5
            done
        done
    ) &
    checkpoints=$!
    wait "$job" || status=$?
    kill "$monitor" 2>/dev/null || true
    wait "$monitor" 2>/dev/null || true
    # Allow the last in-flight immutable-volume transfer to finish before
    # writing the complete checkpoint, so an old ledger cannot land later.
    wait "$checkpoints" 2>/dev/null || true
fi

if [[ "$smoke" == 1 ]]; then
    if [[ "$status" == 0 ]]; then
        python .github/scripts/blomp_smoke.py record "$prod/output"
    elif grep -Eq 'weebcentral.com returned HTTP 403|No saved catalogue or local mirror' "$scratch/worker.log"; then
        echo "Source access is blocked. A verified local chapter mirror is required."
    fi
fi

# Publish media/cache first. A restored receipt must never point to an incomplete upload.
rclone copy "$prod/output" "$state/output" --exclude '/checkpoint/**' "${cache_filter[@]}"
rclone "${storage_check[@]}" "$prod/output" "$state/output" --one-way --exclude '/checkpoint/**' "${cache_filter[@]}"
if [[ -d "$prod/output/checkpoint" ]]; then
    rclone copy "$prod/output/checkpoint" "$state/output/checkpoint"
    rclone "${storage_check[@]}" "$prod/output/checkpoint" "$state/output/checkpoint" --one-way
fi
if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]]; then
    rclone copyto "$scratch/worker.log" "$state/logs/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT.txt"
fi
if [[ "${PHASE:-production}" == download ]]; then
    python .github/scripts/production_status.py paused "$prod/output"
    reported=1
    echo "Download stage ended. Verified chapters are available for production."
    exit "$status"
fi
if [[ "$status" == 0 && -n "$QUEUE_ID" ]]; then
    python - "$prod" <<'PY' || status=$?
import json
import sys
import tomllib
from pathlib import Path

prod = Path(sys.argv[1])
with (prod/"recap.toml").open("rb") as file:
    config = tomllib.load(file)
source = config["source"][config["links"][0]]
first,last = source.get("first_chapter",1),source["last_chapter"]
ordinals = set()
if last == 10000:
    from recap.operator import catalog_end
    last = catalog_end(prod/"output") or last
for ledger in (prod/"output/checkpoint").glob("*/volumes.json"):
    for row in json.loads(ledger.read_text(encoding="utf-8")):
        ordinals.update(chapter["ordinal"] for chapter in row["chapters"])
if last < first or not set(range(first,last+1)).issubset(ordinals):
    print("The available source did not reach the ending chapter in the queue.")
    sys.exit(75)
PY
fi
if [[ "$status" == 0 && "${MANHWA_YOUTUBE_ENABLED:-0}" == 1 ]]; then
    release_options=()
    release_mode=$(python -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1],"rb")).get("release",{}).get("mode",""))' "$prod/recap.toml")
    if [[ "$release_mode" == parts_and_full || ( -z "$release_mode" && "${MANHWA_UPLOAD_PARTS:-0}" == 1 ) ]]; then
        release_options+=(--include-parts)
    fi
    python -m recap.release --output "$prod/output" --remote "$state/output" \
        "${release_options[@]}" \
        --title "Manhwa recap | $(
            python - "$prod/recap.toml" <<'PY'
import sys,tomllib
from pathlib import Path
with Path(sys.argv[1]).open("rb") as f:
    data = tomllib.load(f)
print(data.get("release",{}).get("title") or "Full story")
PY
        )" || status=$?
    if [[ "$status" == 0 && "${MANHWA_CLEAN_AFTER_UPLOAD:-0}" == 1 && "$base" != manhwa-blomp: ]]; then
        rclone delete "$state/output" --include '/videos/*/*/cache/**' \
            --include '/videos/*/*/ingest/**' --include '/sources/**' \
            --drive-use-trash=true || status=$?
    fi
fi
if [[ "$status" == 0 ]]; then
    python .github/scripts/production_status.py completed "$prod/output"
else
    echo "Production paused with exit code $status. Saved work and logs are in the configured private storage."
    python .github/scripts/production_status.py paused "$prod/output"
fi
reported=1
exit "$status"
