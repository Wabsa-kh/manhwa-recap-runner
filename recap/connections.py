"""Set up dedicated Manhwa accounts and send only approved settings to GitHub."""
import argparse
import configparser
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIVATE = ROOT/".private"/"onboarding"
REPO = "Wabsa-kh/manhwa-recap-runner"
COLAB_SCOPES = ",".join(("openid", "https://www.googleapis.com/auth/userinfo.email",
                         "https://www.googleapis.com/auth/cloud-platform",
                         "https://www.googleapis.com/auth/colaboratory"))
SLOTS = ("primary", "2", "3")
SECRET_NAMES = {"drive": "MANHWA_RCLONE_CONFIG", "colab": "MANHWA_COLAB_ADC",
                "reader": "NVIDIA_API_KEY", "voice": "GEMINI_API_KEY",
                "youtube": "MANHWA_YOUTUBE_TOKEN_JSON", "supabase": "MANHWA_SUPABASE_SECRET"}
BLOMP_SECRETS = {"MANHWA_BLOMP_ACCESS_KEY_ID","MANHWA_BLOMP_SECRET_ACCESS_KEY","MANHWA_BLOMP_CRYPT_PASSWORD"}
VARIABLES = {
    "MANHWA_STORAGE_BACKEND": r"drive|blomp",
    "MANHWA_BLOMP_BUCKET": r"[A-Za-z0-9._-]{3,160}",
    "MANHWA_DRIVE_REMOTE": r"[A-Za-z0-9_-]+:",
    "MANHWA_SUPABASE_URL": r"https://[a-z0-9-]+[.]supabase[.]co",
    "MANHWA_SUPABASE_OWNER_ID": r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
    "MANHWA_YOUTUBE_CHANNEL_ID": r"UC[A-Za-z0-9_-]{22}",
    "MANHWA_PRODUCTION_ENABLED": "[01]",
    "MANHWA_YOUTUBE_ENABLED": "[01]",
    "MANHWA_UPLOAD_PARTS": "[01]",
    "MANHWA_BACKEND": "auto|github|colab",
}


def gh(args, value=None):
    try:
        result = subprocess.run(["gh", *args, "--repo", REPO], input=value,
                                capture_output=True, text=True, encoding="utf-8", timeout=25)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("GitHub CLI is unavailable or the request timed out.") from exc
    if result.returncode:
        raise ValueError("GitHub rejected the request. Check your sign-in and access to the Manhwa repository.")
    return result.stdout


def readiness():
    names = {row["name"] for row in json.loads(gh(["secret","list","--json","name"]))}
    values = {row["name"]:row["value"] for row in json.loads(gh(["variable","list","--json","name,value"]))
              if row["name"] in VARIABLES and re.fullmatch(VARIABLES[row["name"]], row["value"])}
    return {"secrets": sorted(names & (set(SECRET_NAMES.values()) | BLOMP_SECRETS | {"MANHWA_GOOGLE_KEYS_JSON", "MANHWA_BLOMP_BUCKET", "MANHWA_COLAB_ADC_2", "MANHWA_COLAB_ADC_3"})),
            "settings":values}


def drive_config(text):
    config = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        config.read_string(text)
    except configparser.Error as exc:
        raise ValueError("Choose a valid rclone configuration file.") from exc
    encrypted = []
    for section in config:
        if config[section].get("type") != "crypt":
            continue
        remote, separator, folder = config[section].get("remote","").partition(":")
        if (separator and folder.strip("/") and remote in config and
                config[remote].get("type") == "drive" and config[section].get("password")):
            encrypted.append(section+":")
    if not encrypted:
        raise ValueError("The file needs an encrypted rclone remote backed by a dedicated Google Drive folder.")
    return sorted(encrypted)


def install(kind, content, slot="primary"):
    if not isinstance(content,str) or not 1 <= len(content.encode("utf-8")) <= 46000:
        raise ValueError("Choose a valid credentials file or enter the key.")
    if kind not in SECRET_NAMES or slot not in SLOTS:
        raise ValueError("Choose a valid connection and account slot.")
    name = SECRET_NAMES[kind]
    if kind == "drive":
        remotes = drive_config(content)
        current = readiness()
        active = current["settings"].get("MANHWA_DRIVE_REMOTE", "manhwa:")
        if name in current["secrets"] and active not in remotes:
            raise ValueError("Keep the active Drive remote in the replacement configuration to preserve resume.")
        if active not in remotes:
            gh(["variable", "set", "MANHWA_DRIVE_REMOTE"], remotes[0])
    elif kind in {"colab", "youtube"}:
        value = json.loads(content)
        if not isinstance(value,dict) or any(not value.get(k) for k in ("client_id","client_secret","refresh_token")):
            raise ValueError("Choose the authorized Google credentials JSON containing an offline refresh token.")
        if kind == "colab":
            if value.get("type") != "authorized_user":
                raise ValueError("Colab requires Google user Application Default Credentials.")
            if slot != "primary":
                name += "_"+slot
        if kind == "youtube" and value.get("scopes") and not all(
                scope in value["scopes"] for scope in
                ("https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly")):
            raise ValueError("YouTube credentials need upload and read-only channel verification access.")
    elif not re.fullmatch(r"[A-Za-z0-9_.-]{20,300}",content.strip()):
        raise ValueError("Enter the provider API key.")
    gh(["secret","set",name], content.strip())


def setting(name, value):
    if name not in VARIABLES or not isinstance(value,str) or not re.fullmatch(VARIABLES[name],value):
        raise ValueError("Enter a valid value for the selected setting.")
    status = readiness()
    installed = set(status["secrets"])
    if name == "MANHWA_PRODUCTION_ENABLED" and value == "1" and not {
        SECRET_NAMES["supabase"]
    } <= installed:
        raise ValueError("Connect Supabase before enabling the schedule.")
    if name == "MANHWA_PRODUCTION_ENABLED" and value == "1":
        if not {"MANHWA_GOOGLE_KEYS_JSON", "GEMINI_API_KEY"} & installed:
            raise ValueError("Connect Google model credentials before enabling the schedule.")
        if status["settings"].get("MANHWA_STORAGE_BACKEND") == "blomp":
            bucket_saved = "MANHWA_BLOMP_BUCKET" in installed or status["settings"].get("MANHWA_BLOMP_BUCKET")
            if not BLOMP_SECRETS <= installed or not bucket_saved:
                raise ValueError("Connect the complete Blomp storage configuration before enabling the schedule.")
        elif SECRET_NAMES["drive"] not in installed:
            raise ValueError("Connect encrypted storage before enabling the schedule.")
    if name == "MANHWA_PRODUCTION_ENABLED" and value == "1" and not {
        "MANHWA_SUPABASE_URL", "MANHWA_SUPABASE_OWNER_ID"
    } <= status["settings"].keys():
        raise ValueError("Add the Supabase project URL and dashboard user ID before scheduling production.")
    if name == "MANHWA_YOUTUBE_ENABLED" and value == "1" and (
        SECRET_NAMES["youtube"] not in installed or "MANHWA_YOUTUBE_CHANNEL_ID" not in status["settings"]
    ):
        raise ValueError("Connect YouTube OAuth and set the channel ID first.")
    gh(["variable","set",name], value)


def authorize(kind, slot, remote):
    PRIVATE.mkdir(parents=True, exist_ok=True)
    if kind == "drive":
        if not shutil.which("rclone"):
            raise SystemExit("Install rclone and reopen the dashboard.")
        file = PRIVATE/"manhwa-rclone.conf"
        name = "manhwa" if slot == "primary" else f"manhwa-{slot}"
        observed = set(subprocess.check_output(["rclone","--config",str(file),"listremotes"],
                                               encoding="utf-8").splitlines())
        if name+":" not in observed:
            source = name+"-drive"
            if source+":" not in observed:
                subprocess.run(["rclone","--config",str(file),"config","create",source,"drive","scope","drive.file",
                                "config_is_local","false" if remote else "true"], check=True)
            # Passwords go through stdin and directly into the private config, never in arguments.
            password = subprocess.check_output(["rclone","obscure","-"], input=secrets.token_urlsafe(36)+"\n",
                                               encoding="utf-8").strip()
            config = configparser.ConfigParser(interpolation=None)
            config.read(file, encoding="utf-8")
            config[name] = {"type":"crypt","remote":source+":Manhwa Studio","password":password}
            temp = file.with_suffix(".tmp")
            with temp.open("w", encoding="utf-8") as stream:
                config.write(stream)
            temp.replace(file)
        verified = subprocess.run(["rclone","--config",str(file),"lsd",name+":"],capture_output=True)
        if verified.returncode:
            raise SystemExit("Drive login verification failed. Check this rclone account before installing it.")
        install("drive", file.read_text(encoding="utf-8"))
        print(f"Drive {name}: is connected and available to Manhwa GitHub Actions.")
    else:
        cloud = Path(os.environ.get("LOCALAPPDATA",""))/"Google/Cloud SDK/google-cloud-sdk/lib/gcloud.py"
        command = [sys.executable,str(cloud)] if cloud.is_file() else (
            [shutil.which("gcloud")] if shutil.which("gcloud") else [])
        if not command:
            raise SystemExit("Install the Google Cloud CLI to authorize Colab.")
        with tempfile.TemporaryDirectory(prefix="manhwa-google-") as sandbox:
            args = ["auth","application-default","login","--scopes="+COLAB_SCOPES,"--disable-quota-project"]
            if remote:
                args.append("--no-launch-browser")
            env = {**os.environ,"CLOUDSDK_CONFIG":sandbox}
            subprocess.run([*command,*args],env=env,check=True)
            install("colab",(Path(sandbox)/"application_default_credentials.json").read_text(encoding="utf-8"),slot)
        print("Colab account saved in the selected Manhwa Actions slot. Confirm runtime access with a smoke run.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("drive","colab"))
    parser.add_argument("slot", choices=SLOTS)
    parser.add_argument("--remote-login", action="store_true")
    args = parser.parse_args()
    try:
        authorize(args.kind,args.slot,args.remote_login)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, ValueError) else
              "Account setup did not finish. Check the provider sign-in and GitHub access.")
        if sys.stdin.isatty():
            input("Press Enter to close.")
        return 1
    if sys.stdin.isatty():
        input("Press Enter to close.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
