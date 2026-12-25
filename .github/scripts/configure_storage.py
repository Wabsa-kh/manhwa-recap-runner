"""Build a private rclone configuration from the worker environment."""
import configparser
import os
from pathlib import Path
import re
import subprocess


def configure(path, env):
    config = configparser.ConfigParser(interpolation=None)
    existing = env.get("RCLONE_CONFIG_CONTENT", "")
    if existing:
        config.read_string(existing)
    if env.get("STORAGE_BACKEND") == "blomp":
        bucket = env.get("BLOMP_BUCKET", "")
        key = env.get("BLOMP_ACCESS_KEY_ID", "")
        secret = env.get("BLOMP_SECRET_ACCESS_KEY", "")
        password = env.get("BLOMP_CRYPT_PASSWORD", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,160}", bucket):
            raise ValueError("Set MANHWA_BLOMP_BUCKET to the exact bucket name.")
        if not all(re.fullmatch(r"[!-~]{8,512}", value) for value in (key, secret, password)):
            raise ValueError("Connect the Blomp S3 credentials and the storage encryption secret.")
        if {"blomp-s3", "manhwa-blomp"}.intersection(config.sections()):
            raise ValueError("The Blomp remote names are reserved.")
        obscured = subprocess.check_output(["rclone", "obscure", "-"], input=password+"\n",
                                           encoding="utf-8").strip()
        config["blomp-s3"] = {
            "type": "s3", "provider": "Other", "endpoint": "https://storage.blomp.com",
            "region": "us-east-1", "force_path_style": "true", "no_check_bucket": "true",
            "access_key_id": key, "secret_access_key": secret,
        }
        config["manhwa-blomp"] = {
            "type": "crypt", "remote": f"blomp-s3:{bucket}/manhwa-studio", "password": obscured,
        }
    if not config.sections():
        raise ValueError("Connect encrypted storage before running production.")
    with path.open("w", encoding="utf-8") as stream:
        config.write(stream)
    path.chmod(0o600)


if __name__ == "__main__":
    import sys

    try:
        configure(Path(sys.argv[1]), os.environ)
    except (ValueError, OSError, configparser.Error, subprocess.SubprocessError) as error:
        raise SystemExit(str(error) if isinstance(error, ValueError) else "Could not prepare secure storage configuration.") from None
