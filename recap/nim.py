"""Small hosted NIM client with content-addressed, validated response caching."""
import hashlib
import json
from .credentials import get_key
import random
import re
import threading
import time
import uuid
from pathlib import Path

import requests


OMNI = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
ULTRA = "nvidia/nemotron-3-ultra-550b-a55b"
ENDPOINT = "https://integrate.api.nvidia.com/v1/chat/completions"


class SplitInput(RuntimeError):
    """The caller can retry a smaller image group."""


class InvalidOutput(ValueError):
    """The provider returned a response that failed a caller's format checks."""


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def json_result(content):
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Empty final answer")
    content = content.strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    result = json.loads(content)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result


class NIM:
    def __init__(self, cache):
        self.cache = Path(cache)
        self.key = get_key()
        self.calls = []
        self.lock = threading.Lock()
        self.next_request = 0.0
        self.interval = 2.0

    def wait_for_slot(self):
        while True:
            with self.lock:
                now = time.monotonic()
                delay = self.next_request - now
                if delay <= 0:
                    self.next_request = now + self.interval
                    return
            time.sleep(delay)

    def ask(self, stage, model, messages, check, *, tokens=2000, reasoning=160, can_split=False,
            format_attempts=8):
        from .progress import note

        body = {"model": model, "messages": messages, "temperature": 0.2,
                "max_tokens": tokens, "stream": False}
        if model == OMNI:
            body["reasoning_budget"] = reasoning
        else:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        signature = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        path = self.cache / stage / f"{signature}.json"
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            check(saved["result"])
            self.record(stage, model, True, 0, {}, 0)
            return saved["result"]
        if not self.key:
            raise ValueError("Set NVIDIA_API_KEY to run an uncached inference request.")
        headers = {"Authorization": "Bearer " + self.key}
        started = time.monotonic()
        error = ""
        invalid = 0
        # Retry only transient transport faults and malformed model responses.
        for attempt in range(8):
            if attempt:
                time.sleep(min(2 ** (attempt - 1) + random.random(), 15))
            try:
                self.wait_for_slot()
                response = requests.post(ENDPOINT, headers=headers, json=body, timeout=(15, 150))
                if response.status_code == 202:
                    pending = response
                    reqid = pending.headers.get("NVCF-REQID") or pending.json().get("requestId", "")
                    if not re.fullmatch(r"[a-zA-Z0-9-]{1,100}", str(reqid)):
                        raise RuntimeError(f"{stage}: NVIDIA queued the job without a request ID.")
                    status_url = "https://api.nvcf.nvidia.com/v2/nvcf/pexec/status/" + reqid
                    for _ in range(32):
                        time.sleep(2)
                        response = requests.get(status_url, headers=headers, timeout=(15, 45))
                        if response.status_code != 202:
                            break
                    if response.status_code == 202:
                        error = "queued request timed out"
                        continue
            except (requests.Timeout, requests.ConnectionError) as exc:
                error = type(exc).__name__
                note("NVIDIA connection timed out or dropped. Retrying.")
                continue
            if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                error = f"HTTP {response.status_code}"
                retry_after = response.headers.get("Retry-After", "")
                if response.status_code == 429:
                    cooldown = max(30, min(int(retry_after), 300)) if retry_after.isdigit() else 40
                    with self.lock:
                        self.next_request = max(self.next_request, time.monotonic() + cooldown)
                        self.interval = min(5.0, self.interval + .35)
                    note(f"NVIDIA rate limit. Waiting {cooldown} seconds before retrying.")
                elif retry_after.isdigit():
                    time.sleep(min(int(retry_after), 120))
                continue
            if response.status_code == 413 and can_split:
                raise SplitInput("The service requested a smaller image payload")
            if response.status_code != 200:
                raise RuntimeError(f"{stage}: NVIDIA returned HTTP {response.status_code}. "
                                   "Check the endpoint, request size and account access.")
            completion = {}
            try:
                completion = response.json()
                result = json_result(completion["choices"][0]["message"]["content"])
                check(result)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
                if can_split:
                    raise SplitInput("The reading could not be matched to both images") from exc
                invalid += 1
                if invalid >= format_attempts:
                    raise InvalidOutput(str(exc)) from exc
                error = str(exc)[:220]
                print(f"{stage}: retrying after response validation ({error}).", flush=True)
                correction = f"Return the complete JSON object. Fix this validation issue: {error}."
                if (isinstance(completion, dict) and completion.get("choices")
                        and completion["choices"][0].get("finish_reason") == "length"):
                    body["max_tokens"] = min(body["max_tokens"] + tokens, max(tokens, 8192))
                    correction += " Use compact JSON and short entries so the full object fits."
                original = messages[-1]["content"]
                updated = (original + "\n" + correction if isinstance(original, str)
                           else [*original, {"type": "text", "text": correction}])
                body["messages"] = [*messages[:-1], {"role": "user", "content": updated}]
                continue
            elapsed = round(time.monotonic() - started, 2)
            usage = completion.get("usage") or {}
            save_json(path, {"model": model, "elapsed_s": elapsed, "usage": usage, "result": result})
            self.record(stage, model, False, elapsed, usage, attempt + 1)
            return result
        message = f"{stage} failed after eight attempts ({error}). Completed work is cached."
        if error.startswith("HTTP 429") or error in {"HTTP 503", "HTTP 502", "HTTP 504", "ReadTimeout", "ConnectTimeout", "ConnectionError"}:
            raise TemporaryServiceLimit(message)
        raise RuntimeError(message)

    def record(self, stage, model, cached, elapsed, usage, attempts):
        with self.lock:
            self.calls.append({"stage": stage, "model": model, "cached": cached,
                               "seconds": elapsed, "attempts": attempts, "usage": usage})


class TemporaryServiceLimit(RuntimeError):
    """A later worker can resume the exact same cached job."""
