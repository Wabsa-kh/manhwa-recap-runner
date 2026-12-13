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
    headers = {"apikey":secret,"Accept-Profile":"manhwa","Content-Profile":"manhwa"}
    if secret.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + secret
    run_id = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if status == "claim":
        args = {"owner":owner, "worker":run_id}
        response = requests.post(url+"/rest/v1/rpc/claim_production_on_drive",headers=headers,
                                 json={**args,"default_remote":os.environ["DRIVE_REMOTE"]},timeout=15)
        if response.status_code == 404:
            response = requests.post(url+"/rest/v1/rpc/claim_production",headers=headers,json=args,timeout=15)
        response.raise_for_status()
        rows = response.json()
        if rows:
            job = rows[0]
            template = Path("recap.cloud.toml").read_text(encoding="utf8")
            quoted = json.dumps(job["series_url"])
            template = template.replace('"https://example.org/replace-with-your-series"', quoted)
            template = template.replace("target_minutes = 10",f"target_minutes = {int(job['target_minutes'])}",1)
            if job.get("closing_message"):
                closing = json.dumps(job["closing_message"], ensure_ascii=False)
                template = template.replace("[video]", "[video]\nclosing_message = "+closing, 1)
            if job.get("part_min") and job.get("part_max"):
                template = template.replace("[video]", "[video]\npart_min = "+str(int(job["part_min"]))
                                            +"\npart_max = "+str(int(job["part_max"])),1)
            if job.get("editorial") is not None:
                encoded = json.dumps(job["editorial"],ensure_ascii=False)
                template = template.replace("[video]","[video]\neditorial_json = "+json.dumps(encoded,ensure_ascii=False),1)
            if job.get("video_height") == 1080:
                template = template.replace("[video]", "[video]\nheight = 1080",1)
            release_mode = job.get("release_mode") or ""
            title = json.dumps(job.get("title") or "Full story",ensure_ascii=False)
            Path(sys.argv[2]).write_text(template + f"\nfirst_chapter = {int(job['first_chapter'])}\n"
                                         f"last_chapter = {int(job['last_chapter'])}\n"
                                         f"\n[release]\ntitle = {title}\n"
                                         f"mode = {json.dumps(release_mode)}\n", encoding="utf8")
            if job.get("storage_remote"):
                Path(sys.argv[2]).with_name("storage-remote").write_text(job["storage_remote"],encoding="ascii")
            print(job["id"])
        return
    queue_id = os.getenv("QUEUE_ID", "")
    if status == "held":
        if not queue_id:
            return
        response = requests.get(url+"/rest/v1/production_queue",headers=headers,params={
            "id":f"eq.{queue_id}","owner_id":f"eq.{owner}","select":"operator_hold",
        },timeout=12)
        response.raise_for_status()
        if any(row["operator_hold"] for row in response.json()):
            print("yes")
        return
    if queue_id and status!="heartbeat":
        change = requests.patch(url+"/rest/v1/production_queue", headers=headers, params={
            "owner_id":f"eq.{owner}", "id":f"eq.{queue_id}", "worker_run_id":f"eq.{run_id}",
        }, json={"status":status,**({"lease_until":None} if status!="running" else {})},timeout=15)
        if not change.ok:
            print(f"Queue update returned HTTP {change.status_code}.", file=sys.stderr)
    from recap.progress import read

    progress = read(os.getenv("RECAP_PROGRESS_FILE",""))
    outputs = []
    if root:
        from recap.operator import catalog_end, details
        config = (root.parent/"recap.toml")
        if config.is_file() and queue_id:
            import tomllib
            with config.open("rb") as f:
                cfg=tomllib.load(f)
            bounds=cfg["source"][cfg["links"][0]]
            receipt = details(root, {"first":bounds.get("first_chapter",1), "last":bounds["last_chapter"],"mode":"link"})
            rows = [row for row in receipt["chapters"] if row.get("download")]
            progress["counts"] = {"download":len(rows),"catalog_end":catalog_end(root)}
            progress["chapter_receipts"] = rows[-200:]
    if root and status!="heartbeat":
        for movie in sorted(root.glob("library/*/full-recap.mp4")):
            if (movie.parent/"assembly.json").is_file():
                outputs.append({"name":"Full recap","bytes":movie.stat().st_size})
        for path in sorted(root.glob("checkpoint/releases/*.json")):
            release = read(path)
            if release.get("verified_private"):
                outputs.append({"name":release.get("title","Private upload"),"youtube_id":release["video_id"]})
    body = {
        "run_id":run_id,"owner_id":owner,"queue_id":queue_id or None,
        "status":"running" if status=="heartbeat" else status,"backend":os.getenv("BACKEND","github"),
        "chapters":chapters,"updated_at":datetime.now(timezone.utc).isoformat(),
        "progress":progress,
    }
    if status!="heartbeat":
        body["outputs"] = outputs
    response = requests.post(url+"/rest/v1/production_runs", headers={
        **headers, "Prefer": "resolution=merge-duplicates,return=minimal",
    },json=body,timeout=15)
    if not response.ok:
        print(f"Dashboard update returned HTTP {response.status_code}.", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException:
        print("Dashboard update failed. Drive remains the source of saved production state.", file=sys.stderr)
        if len(sys.argv) > 1 and sys.argv[1] == "claim":
            sys.exit(1)
