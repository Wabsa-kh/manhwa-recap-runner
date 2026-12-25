"""NVIDIA credentials from the process environment or the current Windows user."""
import argparse
import ctypes
from ctypes import wintypes
import getpass
import os
from pathlib import Path
import sys


TARGET = "ManhwaRecap/NVIDIA"
GENERIC = 1
LOCAL_MACHINE = 2
NOT_FOUND = 1168
BytePtr = ctypes.POINTER(ctypes.c_ubyte)


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", BytePtr), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


CredPtr = ctypes.POINTER(Credential)


def _vault():
    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager is available only on Windows.")
    api = ctypes.WinDLL("advapi32.dll", use_last_error=True, winmode=0x800)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(CredPtr)]
    api.CredReadW.restype = wintypes.BOOL
    api.CredWriteW.argtypes = [CredPtr, wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    api.CredDeleteW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def get_key(target=TARGET, variable="NVIDIA_API_KEY"):
    key = os.environ.get(variable, "").strip()
    if key or sys.platform != "win32":
        return key
    api = _vault()
    item = CredPtr()
    if not api.CredReadW(target, GENERIC, 0, ctypes.byref(item)):
        error = ctypes.get_last_error()
        if error == NOT_FOUND:
            return ""
        raise ctypes.WinError(error)
    try:
        data = ctypes.string_at(item.contents.CredentialBlob, item.contents.CredentialBlobSize)
        return data.decode("utf-16-le")
    finally:
        api.CredFree(item)


def save_key(key, target=TARGET):
    api = _vault()
    encoded = key.strip().encode("utf-16-le")
    if not encoded or len(encoded) > 2560:
        raise ValueError("Enter a nonempty developer key of at most 1280 characters.")
    blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
    item = Credential(Type=GENERIC, TargetName=target, UserName="Manhwa Studio",
                      CredentialBlobSize=len(blob), CredentialBlob=blob, Persist=LOCAL_MACHINE)
    if not api.CredWriteW(ctypes.byref(item), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def clear_key():
    api = _vault()
    if not api.CredDeleteW(TARGET, GENERIC, 0):
        error = ctypes.get_last_error()
        if error != NOT_FOUND:
            raise ctypes.WinError(error)


def main():
    from .google import keys

    target = "ManhwaRecap/Gemini"
    parser = argparse.ArgumentParser(description="Run a series with a privately entered Gemini key.")
    parser.add_argument("action", choices=("run", "save", "clear"))
    parser.add_argument("--config", type=Path, default=Path("recap.toml"))
    args = parser.parse_args()
    if args.action == "clear":
        if not _vault().CredDeleteW(target, GENERIC, 0) and ctypes.get_last_error() != NOT_FOUND:
            raise ctypes.WinError(ctypes.get_last_error())
        return 0
    if args.action == "save":
        save_key(getpass.getpass("Gemini API key: "), target)
        return 0
    if not keys():
        if not sys.stdin.isatty():
            parser.error("Set GEMINI_API_KEY for an unattended run.")
        key = getpass.getpass("Gemini API key (hidden): ").strip()
        if not key:
            parser.error("A Gemini key is required for the series run.")
        if sys.platform == "win32" and input("Save in Windows Credential Manager for later runs? [y/N] ").strip().lower() in {"y", "yes"}:
            save_key(key, target)
        os.environ["GEMINI_API_KEY"] = key
    from .__main__ import main as recap_main
    recap_main(["series", "--config", str(args.config), "--until-done", "--combine"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
