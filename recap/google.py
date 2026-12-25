"""Gemini vision, writing and speech with a process-wide credential pool."""

from copy import deepcopy
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import requests

from .credentials import get_key
from .nim import InvalidOutput, SplitInput, TemporaryServiceLimit, json_result, save_json
from .progress import note

OMNI = os.getenv("MANHWA_GOOGLE_READER", "gemini-3.5-flash-lite")
ULTRA = os.getenv("MANHWA_GOOGLE_WRITER", "gemini-3.8-flash")
BASE = "https://generativelanguage.googleapis.com/v1beta"
_lock = threading.Lock()
_available = {}
EVIDENCE_FIELDS = ("id", "kind", "event", "cue", "art", "uncertain")
EVIDENCE_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {**{field: {"type": "string"} for field in EVIDENCE_FIELDS},
                       "kind": {"type": "string", "enum": ["story", "paratext", "empty"]}},
        "required": list(EVIDENCE_FIELDS),
    }}},
    "required": ["items"],
}
DRAFT_FIELDS = ("id", "line", "transition", "motion", "mood", "camera_focus",
                "background", "layout", "picture_note")
STRING_LIST = {"type": "array", "items": {"type": "string"}}


def object_list(properties, required):
    return {"type": "array", "items": {"type": "object", "properties": properties, "required": required}}


DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "beats": object_list({
            **{name: {"type": "string"} for name in DRAFT_FIELDS},
            "refs": STRING_LIST, "panels": STRING_LIST, "tilt": {"type": "boolean"},
            "cutaway": {"type": ["string", "null"]}, "reveal_at": {"type": "number"},
        }, ["id", "line", "refs"]),
        "memory": object_list({"fact": {"type": "string"}, "refs": STRING_LIST}, ["fact", "refs"]),
        "open_threads": object_list({
            "id": {"type": "string"}, "question": {"type": "string"}, "refs": STRING_LIST,
        }, ["id", "question", "refs"]),
        "resolved_threads": object_list({"id": {"type": "string"}, "refs": STRING_LIST}, ["id", "refs"]),
    },
    "required": ["beats", "memory"],
}


def draft_schema(content):
    try:
        rows = json.loads(content)["current_evidence"]
    except (ValueError, TypeError, KeyError):
        return DRAFT_SCHEMA
    schema = deepcopy(DRAFT_SCHEMA)
    ids = [row["id"] for row in rows]
    pictures = [row["id"] for row in rows if row["usable_picture"]]
    for group in schema["properties"].values():
        group["items"]["properties"]["refs"] = {"type": "array", "items": {"type": "string", "enum": ids}}
    if pictures:
        schema["properties"]["beats"]["items"]["properties"]["id"] = {"type": "string", "enum": pictures}
    return schema


def keys():
    raw = os.getenv("MANHWA_GOOGLE_KEYS_JSON", "")
    if not raw and not os.getenv("GEMINI_API_KEY"):
        raw = get_key("ManhwaRecap/GooglePool", "MANHWA_GOOGLE_KEYS_JSON")
    values = json.loads(raw) if raw else []
    if not isinstance(values, list) or any(not isinstance(key, str) or not key.strip() for key in values):
        raise ValueError("Manhwa Google pool must be a JSON array of API keys.")
    if values:
        return list(dict.fromkeys(key.strip() for key in values))
    key = get_key("ManhwaRecap/Gemini", "GEMINI_API_KEY")
    return [key] if key else []


def post(route, model, body, timeout):
    pool = keys()
    if not pool:
        raise ValueError("Connect a Gemini API key or a Manhwa Google key pool.")
    remaining = set(pool)
    response = None
    while remaining:
        with _lock:
            now = time.monotonic()
            key = min(remaining, key=lambda key: (_available.get((model, key), 0), pool.index(key)))
            slot = _available.get((model, key), 0)
            if slot > now + 20:
                break
            _available[model, key] = max(now, slot) + 12
        time.sleep(max(0, slot-now))
        remaining.remove(key)
        try:
            response = requests.post(BASE + route, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError):
            note("Google connection timed out. Trying another configured key.")
            response = None
            continue
        if response.status_code not in {401, 403, 404, 429}:
            return response
        retry = response.headers.get("Retry-After", "")
        cooldown = max(60, int(retry)) if retry.isdecimal() else 90
        with _lock:
            _available[model, key] = time.monotonic() + cooldown
        note(f"Google HTTP {response.status_code}. Trying another available key.")
    if response is not None and response.status_code in {401, 403, 404}:
        raise RuntimeError(f"Google returned HTTP {response.status_code} for the available keys. Check model access.")
    raise TemporaryServiceLimit("Google keys are cooling down or the service could not be reached. Saved work can resume.")


class Gemini:
    def __init__(self, cache):
        self.cache = Path(cache)
        self.calls = []

    def ask(self, stage, model, messages, check, *, tokens=2000, reasoning=160, can_split=False,
            format_attempts=8):
        if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
            raise ValueError("Invalid Gemini model ID.")
        parts, instructions = [], []
        for message in messages:
            content = message["content"]
            if message["role"] == "system":
                instructions.append({"text": content})
            elif isinstance(content, str):
                parts.append({"text": content})
            else:
                for item in content:
                    if item["type"] == "text":
                        parts.append({"text": item["text"]})
                    else:
                        uri = item["image_url"]["url"]
                        prefix, _, data = uri.partition(",")
                        if prefix not in {"data:image/jpeg;base64", "data:image/png;base64", "data:image/webp;base64"} or not data:
                            raise ValueError("Gemini evidence requires inline image bytes.")
                        parts.append({"inlineData": {"mimeType": prefix[5:-7], "data": data}})
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"temperature": 0.25, "maxOutputTokens": tokens + 1024,
                                     "responseMimeType": "application/json",
                                     "thinkingConfig": {"thinkingLevel": "LOW"}}}
        if instructions:
            body["systemInstruction"] = {"parts": instructions}
        stamp = hashlib.sha256(json.dumps([model, body], sort_keys=True).encode()).hexdigest()
        path = self.cache / stage / f"{stamp}.json"
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            check(saved["result"])
            self.calls.append({"stage": stage, "model": saved.get("model", model),
                               "cached": True, "seconds": 0, "attempts": 0, "usage": {}})
            return saved["result"]
        if stage in {"vision", "verify"}:
            body["generationConfig"]["responseJsonSchema"] = EVIDENCE_SCHEMA
        elif stage == "draft-scene":
            body["generationConfig"]["responseJsonSchema"] = draft_schema(messages[-1]["content"])
        started = time.monotonic()
        active_model = model
        retry_delays = iter((3, 12)) if stage == "draft-scene" else iter(())
        for attempt in range(min(3, format_attempts)):
            while True:
                try:
                    response = post(f"/models/{active_model}:generateContent", active_model, body,
                                    (10, 45 if stage == "draft-scene" else 85))
                except TemporaryServiceLimit:
                    delay = next(retry_delays, None)
                    if delay is None:
                        raise
                else:
                    if response.status_code not in {408, 500, 502, 503, 504}:
                        break
                    delay = next(retry_delays, None)
                    if delay is None:
                        break
                if stage == "draft-scene" and active_model != OMNI:
                    active_model = OMNI
                    note("Gemini writer unavailable. Trying Flash-Lite for this scene.")
                note(f"Google {stage} service interruption. Retrying this scene in {delay} seconds.")
                time.sleep(delay)
            if response.status_code == 413 and can_split:
                raise SplitInput("Google requested a smaller image payload.")
            if response.status_code in {408, 500, 502, 503, 504}:
                note(f"Google {stage} returned HTTP {response.status_code}. Saving the session for retry.")
                raise TemporaryServiceLimit(f"Google returned HTTP {response.status_code}. Saved work can resume.")
            if not response.ok:
                raise RuntimeError(f"Google {stage} returned HTTP {response.status_code}.")
            try:
                answer = response.json()
                output = answer["candidates"][0]["content"]["parts"]
                result = json_result("".join(p.get("text", "") for p in output if not p.get("thought")))
                check(result)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
                if can_split:
                    raise SplitInput("The Gemini result could not be matched to the images.") from error
                if attempt + 1 >= min(3, format_attempts):
                    raise InvalidOutput(str(error)) from error
                note(f"Google response did not match the {stage} format. Retrying validation.")
                body["contents"][0]["parts"] = [*parts, {"text": f"Return the complete JSON and correct this issue: {str(error)[:220]}"}]
                continue
            meta = answer.get("usageMetadata", {})
            usage = {"prompt_tokens": meta.get("promptTokenCount", 0),
                     "completion_tokens": meta.get("candidatesTokenCount", 0),
                     "total_tokens": meta.get("totalTokenCount", 0)}
            elapsed = round(time.monotonic()-started, 2)
            save_json(path, {"model": active_model, "elapsed_s": elapsed, "usage": usage, "result": result})
            self.calls.append({"stage": stage, "model": active_model, "cached": False, "seconds": elapsed,
                               "attempts": attempt+1, "usage": usage})
            return result
