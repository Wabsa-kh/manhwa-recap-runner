"""Remove a synthetic warm-up only when word timestamps verify the cut."""
from difflib import SequenceMatcher
from functools import lru_cache
import os
import re

import numpy as np


LEAD_IN = "Take a breath and picture the road ahead. Every turn brings something new into view."


def opening_time(line, words):
    def normalized(word):
        return re.sub(r"[^a-z0-9]", "", word.casefold())

    prefix = [normalized(token) for token in LEAD_IN.split()]
    opening = [token for word in line.split()[:12] if (token := normalized(word))]
    observed = [(token, word) for word in words if (token := normalized(word.word))]
    observed = observed[:len(prefix)+len(opening)+4]
    matcher = SequenceMatcher(None, prefix+opening, [token for token, _ in observed], autojunk=False)
    matches = {a+i: b+i for a, b, n in matcher.get_matching_blocks() for i in range(n)}
    first = len(prefix)
    lead_tail = [matches[i] for i in range(first-5, first) if i in matches]
    if (not opening or not all(i in matches for i in range(first, first+min(3, len(opening))))
            or len(lead_tail) < 3 or not 1 <= matches[first] - lead_tail[-1] <= 2
            or matcher.ratio() < .68):
        raise ValueError("The narration warm-up boundary could not be verified.")
    start_index = matches[first]
    previous, start = observed[start_index-1][1], observed[start_index][1]
    if not 1 < previous.end <= start.start < 15:
        raise ValueError("The warm-up and the opening sentence overlap.")
    return min(start.start, max(previous.end+.015, start.start-.19))


@lru_cache(maxsize=1)
def recognizer():
    from faster_whisper import WhisperModel
    return WhisperModel(os.environ.get("RECAP_WHISPER_MODEL", "tiny.en"),
                        device="cpu", compute_type="int8", cpu_threads=4)


def remove_warm_up(line, samples, rate):
    signal = np.frombuffer(samples, dtype="<i2")[:16*rate].astype(np.float32) / 32768
    # Whisper expects float32 audio at 16 kHz.
    signal = np.interp(np.arange(int(len(signal)*16000/rate))*rate/16000,
                       np.arange(len(signal)), signal).astype(np.float32)
    segments, _ = recognizer().transcribe(signal, language="en", word_timestamps=True, beam_size=5)
    cut = opening_time(line, [word for segment in segments for word in segment.words])
    return samples[2*round(cut*rate):]
