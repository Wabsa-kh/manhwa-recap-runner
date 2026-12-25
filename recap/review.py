"""Review narration without having the model reproduce a large source packet."""
import json
from copy import deepcopy

from .google import ULTRA


def review_chapter(client, packet, check):
    compact = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    draft = packet["draft"]
    cues = {r["id"]: r["cue"] for r in packet["current_evidence"]}
    brief = [{"id": b["id"], "line": b["line"], "evidence": [cues[r] for r in b["refs"] if r in cues]}
             for b in draft["beats"]]
    prompt = ("Fact-check these spoken lines against the supplied comic cues and editor notes. "
              "Return ONLY a tiny JSON object with changes to unsupported lines, e.g. "
              '{"fixes":[{"id":"existing picture ID","line":"corrected simple third-person past tense line"}]}. '
              'Use {"fixes":[]} when accurate. Include drop_memory with indices of unsupported memory facts, '
              'if any. Use drop_open_threads and drop_resolved_threads to remove unsupported changes '
              'by index. An interrupted scene, flashback, announcement or preview does not establish '
              'an outcome unless the cited scene shows it. Preserve who did what and when.')
    ids = {b["id"] for b in draft["beats"]}

    def apply(data):
        if not isinstance(data.get("fixes"), list):
            raise ValueError("fixes must be a list")
        fixes = {r["id"]: r["line"] for r in data["fixes"]}
        if len(fixes) != len(data["fixes"]) or fixes.keys() - ids:
            raise ValueError("Change only distinct supplied beat IDs")
        result = deepcopy(draft)
        dropped = data.get("drop_memory", [])
        if not isinstance(dropped, list) or any(type(i) is not int or not 0 <= i < len(result["memory"]) for i in dropped):
            raise ValueError("drop_memory must contain supplied indices")
        result["memory"] = [row for i, row in enumerate(result["memory"]) if i not in dropped]
        for name in ("open_threads","resolved_threads"):
            items = result.get(name,[])
            removed = data.get("drop_"+name,[])
            if not isinstance(removed,list) or any(type(i) is not int or not 0 <= i < len(items) for i in removed):
                raise ValueError("Continuity corrections must cite supplied list indices.")
            if name in result:
                result[name] = [item for i,item in enumerate(items) if i not in removed]
        for beat in result["beats"]:
            beat["line"] = fixes.get(beat["id"], beat["line"])
        result["edits"] = [f"{sid}: corrected spoken line against cited evidence" for sid in fixes]
        result["open"] = []
        check(result)
        return result

    memory = [[i, row["fact"], [cues[r] for r in row["refs"] if r in cues]] for i, row in enumerate(draft["memory"])]
    threads = {}
    for field in ("open_threads","resolved_threads"):
        threads[field] = [{**item,"evidence":[cues[ref] for ref in item["refs"] if ref in cues]}
                          for item in draft.get(field,[])]
    message = compact({"beats":brief,"memory":memory,**threads,
                       "prior_threads":packet.get("open_threads",[]),
                       "notes":packet.get("editor_checked_facts",[])})
    edits = client.ask("review-lines", ULTRA, [{"role":"system","content":prompt},
                       {"role":"user","content":message}], apply, tokens=900, format_attempts=2)
    return apply(edits)
