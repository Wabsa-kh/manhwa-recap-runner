"""Report private run summaries without forwarding source URLs or media."""
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

import requests


def main():
    status = sys.argv[1]
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    secret = os.getenv("SUPABASE_SECRET_KEY", "")
    owner = os.getenv("SUPABASE_OWNER_ID", "")
    if not (url and secret and owner):
        return
    if not url.startswith("https://"):
        raise ValueError("The Supabase project URL must use HTTPS.")
    root = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    chapters = 0
    if root:
        for ledger in root.glob("checkpoint/*/volumes.json"):
            chapters += sum(len(row["chapters"]) for row in json.loads(ledger.read_text(encoding="utf8")))
    headers = {"apikey": secret}
    if status == "claim":
        response = requests.get(url+"/rest/v1/production_queue", headers=headers, params={
            "select": "id,series_url,last_chapter", "owner_id": f"eq.{owner}",
            "status": "in.(queued,running,paused)", "order": "created_at.asc", "limit": 1,
        }, timeout=15)
        response.raise_for_status()
        rows = response.json()
        if rows:
            job = rows[0]
            template = Path("recap.cloud.toml").read_text(encoding="utf8")
            quoted = json.dumps(job["series_url"])
            template = template.replace('"https://example.org/replace-with-your-series"', quoted)
            Path(sys.argv[2]).write_text(template + f"\nlast_chapter = {int(job['last_chapter'])}\n", encoding="utf8")
            print(job["id"])
        return
    queue_id = os.getenv("QUEUE_ID", "")
    if queue_id:
        change = requests.patch(url+"/rest/v1/production_queue", headers=headers, params={
            "owner_id":f"eq.{owner}", "id":f"eq.{queue_id}",
        }, json={"status":status},timeout=15)
        if not change.ok:
            print(f"Queue update returned HTTP {change.status_code}.", file=sys.stderr)
    response = requests.post(url+"/rest/v1/production_runs", headers={
        "apikey": secret, "Prefer": "resolution=merge-duplicates,return=minimal",
    }, json={
        "run_id": f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}",
        "owner_id": owner, "status": status, "backend": os.getenv("BACKEND", "github"),
        "chapters": chapters, "updated_at": datetime.now(timezone.utc).isoformat(),
    }, timeout=15)
    if not response.ok:
        print(f"Dashboard update returned HTTP {response.status_code}.", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException:
        print("Dashboard update failed. Drive remains the source of saved production state.", file=sys.stderr)
        if len(sys.argv) > 1 and sys.argv[1] == "claim":
            sys.exit(1)
