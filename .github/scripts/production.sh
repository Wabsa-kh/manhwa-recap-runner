#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ "${BACKEND:-github}" =~ ^(github|colab)$ ]]
: "${RCLONE_CONFIG_CONTENT:?Add the dedicated Drive config as MANHWA_RCLONE_CONFIG}"
: "${NVIDIA_API_KEY:?Add NVIDIA_API_KEY to this repository}"
: "${GEMINI_API_KEY:?Add GEMINI_API_KEY to this repository}"
scratch=$(mktemp -d)
export RCLONE_CONFIG="$scratch/drive.conf"
printf '%s' "$RCLONE_CONFIG_CONTENT" > "$RCLONE_CONFIG"
unset RCLONE_CONFIG_CONTENT
base="${DRIVE_REMOTE%/}"
[[ "$base" =~ ^[A-Za-z0-9_-]+:$ ]]
rclone config dump | python -c 'import json,sys; config=json.load(sys.stdin); sys.exit(0 if config.get(sys.argv[1],{}).get("type")=="crypt" else "Production requires a dedicated rclone crypt remote.")' "${base%:}"
state="${base}manhwa-production/state"
prod="$scratch/job"
mkdir -p "$prod/output" "$prod/data/cloud-source"
trap 'rm -rf -- "$scratch"' EXIT
cp -R recap requirements.txt "$prod/"
cp recap.cloud.toml "$prod/recap.toml"
QUEUE_ID=$(python .github/scripts/production_status.py claim "$prod/recap.toml")
export QUEUE_ID
if [[ -n "$QUEUE_ID" ]]; then
    [[ "$QUEUE_ID" =~ ^[a-f0-9-]{36}$ ]]
    state="${base}manhwa-production/queue/$QUEUE_ID"
elif grep -Fq 'example.org/replace-with-your-series' "$prod/recap.toml"; then
    echo "No queued series. Configure a source or queue one from the dashboard."
    exit 0
fi

# Keep the source and worker state in different Drive folders.
# Optional mirror: an ordered chapter folder under manhwa-production/source.
rclone mkdir "$state/source"
rclone mkdir "$state/output"
rclone copy "$state/source" "$prod/data/cloud-source"
if [[ -z "$(find "$prod/data/cloud-source" -type f -print -quit)" ]]; then
    rmdir "$prod/data/cloud-source"
fi
rclone copy "$state/output" "$prod/output"
python .github/scripts/production_status.py running

status=0
if [[ "$BACKEND" == 'colab' ]]; then
    : "${COLAB_ADC_JSON:?Add the new Colab OAuth file as MANHWA_COLAB_ADC}"
    python -m pip install 'google-colab-cli'
    export GOOGLE_APPLICATION_CREDENTIALS="$scratch/colab-adc.json"
    printf '%s' "$COLAB_ADC_JSON" > "$GOOGLE_APPLICATION_CREDENTIALS"
    unset COLAB_ADC_JSON
    session="manhwa-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
    trap 'colab --auth adc stop -s "$session" >/dev/null 2>&1 || true; rm -rf -- "$scratch"' EXIT
    tar --exclude='__pycache__' -cf "$scratch/job.tar" -C "$prod" .
    python -c 'import json,os,sys; json.dump({k:os.environ[k] for k in ("NVIDIA_API_KEY","GEMINI_API_KEY")},sys.stdout)' > "$scratch/model.json"
    colab --auth adc new -s "$session"
    colab --auth adc upload -s "$session" "$scratch/job.tar" /content/manhwa-job.tar
    colab --auth adc upload -s "$session" "$scratch/model.json" /content/manhwa-model.json
    timeout 230m colab --auth adc exec -s "$session" -f .github/scripts/colab_production.py >"$scratch/worker.log" 2>&1 || status=$?
    colab --auth adc download -s "$session" /content/manhwa-output.tar "$scratch/output.tar"
    python -c 'import sys,tarfile; f=tarfile.open(sys.argv[1]); f.extractall(sys.argv[2],filter="data")' "$scratch/output.tar" "$prod"
    status=$(cat "$prod/worker-status")
    [[ "$status" =~ ^[0-9]+$ ]]
else
    (cd "$prod" && timeout 235m python -m recap series --config recap.toml --out output --until-done --narrate --combine) >"$scratch/worker.log" 2>&1 || status=$?
fi

# Publish media/cache first. A restored receipt must never point to an incomplete upload.
rclone copy "$prod/output" "$state/output" --exclude '/checkpoint/**' --exclude '**/.recap-render-*/**' --exclude '**/.running' --exclude '**/.series-running'
rclone cryptcheck "$prod/output" "$state/output" --one-way --exclude '/checkpoint/**' --exclude '**/.recap-render-*/**' --exclude '**/.running' --exclude '**/.series-running'
if [[ -d "$prod/output/checkpoint" ]]; then
    rclone copy "$prod/output/checkpoint" "$state/output/checkpoint"
    rclone cryptcheck "$prod/output/checkpoint" "$state/output/checkpoint" --one-way
fi
if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]]; then
    rclone copyto "$scratch/worker.log" "$state/logs/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT.txt"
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
last = config["source"][config["links"][0]]["last_chapter"]
ordinals = set()
for ledger in (prod/"output/checkpoint").glob("*/volumes.json"):
    for row in json.loads(ledger.read_text(encoding="utf-8")):
        ordinals.update(chapter["ordinal"] for chapter in row["chapters"])
if not set(range(1, last+1)).issubset(ordinals):
    print("The available source did not reach the ending chapter in the queue.")
    sys.exit(75)
PY
fi
if [[ "$status" == 0 ]]; then
    python .github/scripts/production_status.py completed "$prod/output"
else
    echo "Production paused with exit code $status. Saved work and logs are on the configured Drive."
    python .github/scripts/production_status.py paused "$prod/output"
fi
exit "$status"
