"""Verify and privately publish a completed compilation with a durable receipt."""
from .checkpoint import storage_check

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from .nim import save_json
from .progress import read, report


API = "https://www.googleapis.com"
CHUNK = 16 * 1024 * 1024


def upload_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in {"www.googleapis.com", "youtube.googleapis.com"}
            or parsed.fragment or not parsed.path.startswith("/upload/")):
        raise ValueError("The upload service returned an invalid session location.")
    return url


def offset(response, total):
    match = re.fullmatch(r"bytes=0-(\d+)", response.headers.get("Range", ""))
    value = int(match[1])+1 if match else 0
    if not 0 <= value < total:
        raise ValueError("The upload service returned an invalid byte offset.")
    return value


def api_ok(response, allowed=(200,201)):
    if response.status_code not in allowed:
        raise RuntimeError(f"YouTube returned HTTP {response.status_code}. The saved upload state was retained.")


def publish(path, receipt, channel, title, description, client, checkpoint):
    with path.open("rb") as file:
        digest = hashlib.file_digest(file,"sha256").hexdigest()
    total = path.stat().st_size
    state = read(receipt)
    identity = {"sha256":digest,"channel":channel,"privacy":"private","bytes":total,"title":title}
    if state and any(state.get(field)!=identity[field] for field in ("sha256","channel","privacy","bytes")):
        raise ValueError("The saved upload belongs to different media or a different channel.")

    def commit(**fields):
        state.update(identity,**fields)
        save_json(receipt,state)
        checkpoint(receipt)

    response = client.get(API+"/youtube/v3/channels",params={"part":"id","mine":"true"},timeout=25,
                          allow_redirects=False)
    api_ok(response)
    if channel not in {row["id"] for row in response.json().get("items",[])}:
        raise ValueError("The authorized YouTube account does not match the configured channel.")
    if not state.get("video_id"):
        if state.get("state") in {"starting","needs_review"}:
            raise RuntimeError("The prior upload needs review before a new session can be created.")
        if not state.get("session"):
            commit(state="starting")
            response = client.post(
                API+"/upload/youtube/v3/videos",params={"uploadType":"resumable","part":"snippet,status"},
                json={"snippet":{"title":title,"description":description,"categoryId":"24",
                                 "tags":["Manhwa recap","Webtoon recap",title[:75]]},
                      "status":{"privacyStatus":"private","selfDeclaredMadeForKids":False}},
                headers={"X-Upload-Content-Length":str(total),"X-Upload-Content-Type":"video/mp4"},
                timeout=40,allow_redirects=False)
            if response.status_code not in (200,201):
                commit(state="ready")
                api_ok(response)
            commit(state="uploading",session=upload_url(response.headers.get("Location","")))
        session = upload_url(state["session"])
        response = client.put(session,data=b"",headers={"Content-Range":f"bytes */{total}"},
                              timeout=35,allow_redirects=False)
        with path.open("rb") as file:
            while response.status_code==308:
                start = offset(response,total)
                file.seek(start)
                data = file.read(CHUNK)
                if not data:
                    raise RuntimeError("The video changed during upload.")
                response = client.put(session,data=data,headers={"Content-Type":"video/mp4",
                    "Content-Range":f"bytes {start}-{start+len(data)-1}/{total}"},
                    timeout=120,allow_redirects=False)
                if response.status_code==308 and offset(response,total)<=start:
                    raise RuntimeError("The upload made no progress. Its session was saved.")
            if response.status_code in (404,410):
                commit(state="needs_review")
            api_ok(response)
            video_id = response.json().get("id","")
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}",video_id):
                raise RuntimeError("YouTube did not return a verifiable video ID.")
            commit(state="processing",video_id=video_id,session=None)

    response = client.get(API+"/youtube/v3/videos",params={
        "id":state["video_id"],"part":"snippet,status,processingDetails",
    },timeout=25,allow_redirects=False)
    api_ok(response)
    items = response.json().get("items",[])
    if not items or items[0].get("snippet",{}).get("channelId")!=channel or (
            items[0].get("status",{}).get("privacyStatus")!="private"):
        raise RuntimeError("Could not verify the private video on the configured channel.")
    status = items[0].get("processingDetails",{}).get("processingStatus")
    if status!="succeeded":
        raise RuntimeError(f"YouTube processing is {status if status in {'processing','failed','terminated'} else 'pending'}.")
    commit(state="published",verified_private=True)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--remote",required=True)
    parser.add_argument("--title",default="Manhwa recap")
    parser.add_argument("--include-parts",action="store_true")
    args = parser.parse_args()
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    report("upload")
    videos = sorted(path for path in args.output.glob("library/*/full-recap.mp4")
                    if (path.parent/"assembly.json").is_file())
    if len(videos)!=1:
        raise SystemExit("Publishing requires exactly one completed full recap.")
    video = videos[0]
    series = video.parent.name
    release_items = [(video,series,args.title,"Full Manhwa recap.")]
    if args.include_parts:
        parts = read(video.parent/"assembly.json").get("volumes",[])
        for index,volume in enumerate(parts,1):
            if not re.fullmatch(r"chapters-\d+-\d+",volume):
                raise ValueError("The verified assembly contains an invalid part.")
            item = args.output/"videos"/series/volume/"video/recap.mp4"
            intro, ending = (item.with_name(name) for name in ("intro.mp4","ending.mp4"))
            if intro.is_file() or ending.is_file():
                from .library import join
                packaged = item.with_name("with-ending.mp4")
                if not packaged.is_file():
                    join([path for path in (intro,item,ending) if path.is_file()], packaged)
                    target = args.remote.rstrip("/") + "/" + packaged.parent.relative_to(args.output).as_posix()
                    subprocess.run(["rclone","copyto",str(packaged),target+"/"+packaged.name],
                                   check=True,capture_output=True)
                    subprocess.run(["rclone",*storage_check(),str(packaged.parent),target,
                                    "--one-way","--include","/"+packaged.name],check=True,capture_output=True)
                item = packaged
            _,first,last = volume.split("-")
            release_items.append((item,f"{series}-{volume}",f"{args.title} | Part {index}",
                                  f"Manhwa recap covering chapters {int(first)} to {int(last)}."))
    channel = os.environ["YOUTUBE_CHANNEL_ID"]
    def checkpoint(path):
        remote = args.remote.rstrip("/")+"/checkpoint/releases/"+path.name
        subprocess.run(["rclone","copyto",str(path),remote],check=True,capture_output=True)
        subprocess.run(["rclone",*storage_check(),str(path.parent),remote.rsplit("/",1)[0],
                        "--include","/"+path.name,"--one-way"],check=True,capture_output=True)
    with AuthorizedSession(Credentials.from_authorized_user_info(json.loads(os.environ["YOUTUBE_TOKEN_JSON"]))) as client:
        for item,name,title,description in release_items:
            receipt = args.output/"checkpoint"/"releases"/(name+".json")
            if not read(receipt).get("video_id"):
                streams = json.loads(subprocess.check_output(["ffprobe","-v","error","-show_entries",
                    "stream=codec_type","-of","json",str(item)]))["streams"]
                if not {"video","audio"}.issubset(row["codec_type"] for row in streams):
                    raise ValueError("An upload requires a narrated video and its audio track.")
                subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(item),"-f","null","-"],check=True)
            publish(item,receipt,channel,title[:100],description,client,checkpoint)
    print("Private YouTube upload verified.",flush=True)


if __name__=="__main__":
    try:
        main()
    except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        raise SystemExit("Private upload is pending or needs review. The verified Drive export was retained.")
