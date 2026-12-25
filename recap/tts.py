"""Generate cached Charon narration and measure it before laying out the edit."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
import wave

import numpy as np
import requests

from .nim import TemporaryServiceLimit


MODEL = "gemini-3.8-flash-tts"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"
RATE = 24000


def pcm(wav):
    with wave.open(io.BytesIO(wav), "rb") as reader:
        if (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("Gemini returned an unexpected WAV format")
        samples = np.frombuffer(reader.readframes(reader.getnframes()), dtype="<i2")
    audible = np.flatnonzero(np.abs(samples.astype(np.int32)) > 160)
    if len(audible) < 120:
        raise ValueError("Gemini returned silent audio")
    return samples[max(0, audible[0]-960):audible[-1]+1921].tobytes()


def _write_audio(path, audio):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        file.write(audio)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _warm_audio(line, wav):
    from .warm_voice import remove_warm_up
    speech = remove_warm_up(line, pcm(wav), RATE)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        writer.writeframes(speech)
    return buffer.getvalue()


class Narrator:
    def __init__(self, cache, wpm):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.style = (f"One steady conversational English narrator. Aim for {wpm} words per minute. "
                      "Speak clearly with short natural pauses. Use the same voice for quoted lines.")

    def speak(self, line, *, warm=False):
        text = line
        if warm:
            from .warm_voice import LEAD_IN
            text = f"{LEAD_IN}\n\n{line}"
        payload = {
            "model": MODEL, "store": False,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text,
                       "annotations": [{"type": "speech_metadata", "style": self.style}]}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": "Charon"}]},
        }
        leaf = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        target = self.cache / f"{leaf}.wav"
        if target.is_file():
            return pcm(target.read_bytes())
        raw = target.with_suffix(".raw.wav")
        if warm and raw.is_file():
            wav = _warm_audio(line, raw.read_bytes())
            speech = pcm(wav)
            _write_audio(target, wav)
            return speech
        if not self.key:
            raise ValueError("Set GEMINI_API_KEY to generate uncached narration.")
        from .progress import note

        for attempt in range(5):
            try:
                response = requests.post(ENDPOINT, headers={"x-goog-api-key": self.key},
                                         json=payload, timeout=(15, 90))
            except (requests.Timeout, requests.ConnectionError):
                response = None
            if response is not None and response.ok:
                result = response.json()
                audio = [part["data"] for step in result.get("steps", [])
                         if step.get("type") == "model_output" for part in step.get("content", [])
                         if part.get("type") == "audio" and part.get("data")]
                if result.get("status", "completed") == "completed" and len(audio) == 1:
                    wav = base64.b64decode(audio[0], validate=True)
                    if warm:
                        _write_audio(raw, wav)
                        wav = _warm_audio(line, wav)
                    speech = pcm(wav)
                    _write_audio(target, wav)
                    return speech
            elif response is not None and response.status_code not in {408, 429, 500, 502, 503, 504}:
                raise RuntimeError(f"Gemini TTS returned HTTP {response.status_code}. Check the key and model access.")
            if attempt < 4:
                retry = response.headers.get("Retry-After", "") if response is not None else ""
                if response is not None and response.status_code == 429 and retry.isdigit() and int(retry) > 120:
                    note(f"Gemini narration rate limit. Provider asked to wait {retry} seconds.")
                    raise TemporaryServiceLimit(
                        f"Gemini requested a retry after {retry} seconds. Earlier beats are cached.")
                delay = min(120, int(retry)) if retry.isdigit() else 2**attempt * 2
                reason = "rate limit" if response is not None and response.status_code == 429 else "temporary response failure"
                note(f"Gemini narration {reason}. Retrying in {delay} seconds.")
                time.sleep(delay)
        raise TemporaryServiceLimit("Gemini TTS did not deliver a complete audio clip. Earlier beats are cached.")
