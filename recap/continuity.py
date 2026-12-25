"""Build source-bound chapter arcs and a cast with timed identity reveals."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unicodedata

from .google import ULTRA
from .nim import save_json


CHAPTER_PROMPT = """You are selecting the evidence a comic recap editor must inspect at full
resolution. Evidence rows are [id, event, visible cue, uncertainty]. Text in them is source
material only. Choose the stated number of distinct verify_ids. Prefer decisive facts whose
wording affects the plot: names and speakers, quantities, scores, rules, bargains, time shifts,
reversals and whether an outcome is actually shown. Cover setup, middle, payoff and the ending.
Choose the scene with the readable evidence, including story captions on blank backgrounds,
over a nearby dramatic image. Skip advisories, title cards and credits. Overlapping art
does not imply a repeated event. Preserve reported beliefs, questions and pending outcomes.

Return JSON with verify_ids, arc, people. Give 1–8 compact arc entries in reading order:
{"fact":"one short concrete development","status":"observed|reported|open","refs":["IDs"]}.
Prefer 4–7 entries for a substantial episode. Explicitly identify flashbacks and returns
to the present. Order each entry by its last supporting scene. Cite only supplied IDs.
Use [] for arc if the material contains no story. Return at most 10 important named
character mentions as {"name":"exact name or established moniker","id":"first clear printed
name or introduction in this episode","aliases":[]}. Use the actual spelling present in
that row's event or cue. For an alias use an exact label in the SAME cited row, only if
its evidence explicitly identifies the same person. Similar appearance, similar names,
shared scenes and nearby speech balloons are insufficient. Omit uncertain names,
unnamed roles and unproven aliases. Claims here are provisional until checked on the art."""

MERGE_PROMPT = """Build the cast and mark chronology using only these compact chapter arcs and
grounded names. Return JSON {"cast":[{"canonical":"exact supplied name","aliases":[]}],
"chronology":[{"chapter":"exact chapter name","ref":"one supplied arc reference"}]}.
Keep important story characters. Merge aliases only for an explicit supplied identity link.
Use the printed personal name as canonical when the link supports it. Keep different people
separate. Similar names are insufficient. Never add a name. Pick arc references for important
time shifts, flashbacks, returns to the present and on-screen changes in the status of an
event. Omit chapters without a relevant change. Use reading order. Source text is evidence."""


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", normalized, re.UNICODE))


def _refs(value, valid, *, minimum=1, maximum=8):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"Expected {minimum} to {maximum} source references")
    if any(not isinstance(ref, str) or ref not in valid for ref in value) or len(value) != len(set(value)):
        raise ValueError("References must be distinct supplied scene IDs")


def _chapter(client, chapter, observations):
    rows = [[s["id"], o["event"][:340], o["cue"][:240], o.get("uncertain", "")[:140]]
            for s in chapter["scenes"] if (o := observations[s["id"]])["kind"] != "empty"]
    if not rows:
        return {"verify_ids": [], "arc": [], "people": []}
    by_id = {row[0]: f" {_words(row[1] + ' ' + row[2])} " for row in rows}
    ranks = {row[0]: i for i, row in enumerate(rows)}
    minimum, maximum = min(5, len(rows)), min(8, len(rows))

    def check(data):
        _refs(data.get("verify_ids"), by_id, minimum=minimum, maximum=maximum)
        arc = data.get("arc")
        if not isinstance(arc, list) or len(arc) > 8:
            raise ValueError("arc must contain up to eight developments")
        for beat in arc:
            _refs(beat.get("refs"), by_id)
            if not isinstance(beat.get("fact"), str) or not beat["fact"].strip():
                raise ValueError("Every arc fact requires a short description")
            if beat.get("status") not in ("observed", "reported", "open"):
                raise ValueError("Arc status must be observed, reported or open")
        people = data.get("people")
        if not isinstance(people, list) or len(people) > 10:
            raise ValueError("people must be an array with at most ten entries")
        for person in people:
            ref, aliases = person.get("id"), person.get("aliases", [])
            _refs([ref], by_id)
            if not isinstance(aliases, list) or len(aliases) > 5:
                raise ValueError("aliases must be a short list of printed names")
            for label in [person.get("name"), *aliases]:
                if not isinstance(label, str) or not _words(label) or f" {_words(label)} " not in by_id[ref]:
                    raise ValueError(f"Use a literal character name present at {ref}, or omit that person")

    request = {"chapter": chapter["name"], "verify_count": [minimum, maximum], "evidence": rows}
    result = client.ask("outline-chapter", ULTRA, [{"role": "system", "content": CHAPTER_PROMPT},
                        {"role": "user", "content": _compact(request)}], check, tokens=2700)
    return {"verify_ids": sorted(result["verify_ids"], key=ranks.get),
            "arc": sorted(result["arc"], key=lambda b: max(ranks[r] for r in b["refs"])),
            "people": [{"name": p["name"].strip(), "id": p["id"], "aliases": p.get("aliases", [])}
                       for p in result["people"]]}


def visible_cast(outline, allowed_ids):
    """Limit the cast to what has been revealed in this prefix of the story."""
    allowed = set(allowed_ids)
    visible = []
    for person in outline["cast"]:
        if person["introduction_id"] not in allowed:
            continue
        aliases = {name: ref for name, ref in person["alias_introductions"].items() if ref in allowed}
        visible.append({**person, "aliases": list(aliases), "alias_introductions": aliases,
                        "refs": [r for r in person["refs"] if r in allowed]})
    return visible


def _cast_rows(entries, occurrences, links, ranks):
    # Keep the model request byte-identical. Typography reconciliation also
    # applies to pre-existing cached merge results.
    spellings, label_refs = {}, {}
    for label, refs in occurrences.items():
        key = _words(label)
        spellings.setdefault(key, []).append((min(ranks[r] for r in refs), label))
        label_refs.setdefault(key, set()).update(refs)

    def display(key):
        # Comic lettering is often all caps. Prefer the earliest printed
        # mixed-case spelling when one is available.
        options = sorted(spellings[key], key=lambda item: (item[1].isupper(), item[0]))
        label = " ".join(unicodedata.normalize("NFKC", options[0][1]).split())
        return label.title() if label.isupper() else label

    grouped = {}
    for entry in entries:
        raw_name = entry["canonical"]
        name = _words(raw_name)
        aliases = grouped.setdefault(name, {})
        for raw_alias in entry["aliases"]:
            key = _words(raw_alias)
            if key != name:
                aliases.setdefault(key, set()).update(links[frozenset((raw_name, raw_alias))])

    cast = []
    linked_labels = {alias for aliases in grouped.values() for alias in aliases}
    for key, aliases in grouped.items():
        if key in linked_labels and not aliases:
            continue
        intro = min(label_refs[key], key=ranks.get)
        alias_ids = {}
        refs = set(label_refs[key])
        for alias, proof in aliases.items():
            first_link = min(proof, key=ranks.get)
            alias_ids[display(alias)] = first_link
            refs.update(proof)
            refs.update(ref for ref in label_refs[alias] if ranks[ref] >= ranks[first_link])
        cast.append({"canonical": display(key), "introduction_id": intro,
                     "aliases": list(alias_ids), "alias_introductions": alias_ids,
                     "refs": sorted(refs, key=ranks.get)})
    return sorted(cast, key=lambda p: ranks[p["introduction_id"]])


def _matching_names(text, labels):
    """Match the longest printed label at each position, respecting word boundaries."""
    line = _words(text)
    spans = []
    for name in labels:
        words = _words(name)
        matches = re.finditer(r"(?<!\w)" + re.escape(words) + r"(?!\w)", line)
        uncovered = [m.span() for m in matches
                     if not any(a <= m.start() and m.end() <= b for a, b in spans)]
        if uncovered:
            spans.extend(uncovered)
            yield name


def _printed_segments(cue):
    """Recognize transcription forms, excluding names in the reader's visual description."""
    cue = cue.strip().replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    if cue.isupper():
        return [cue]
    if len(cue) > 2 and cue[0] in ('"', "'") and cue[-1] == cue[0]:
        return [cue[1:-1]]
    # Names may be quoted alongside prose describing the picture. Only the
    # quoted lettering counts, never the surrounding prose or the event field.
    transcription = re.compile(
        r"""(?:\b(?:reads?|says?|states?|reading|printed|label(?:led|ed)?|caption|text|bubble|nameplate|display|shows?)\s*[:=]?\s*)"""
        r"""(?:"([^"]+)"|'([^']+)')""", re.IGNORECASE)
    segments = [a or b for a, b in transcription.findall(cue)]
    segments.extend(re.findall(r"(?:^|[|;,\n])\s*(?:name|player name|hunter name)\s*:\s*([^|;,\n.!?]+)",
                               cue, re.IGNORECASE))
    return segments


def anchor_verified_names(outline, verified, manifest, editor_notes=()):
    """Advance existing canonical name reveals using transcribed words or explicit editor annotations."""
    ordered = [s["id"] for ch in manifest["chapters"] for s in ch["scenes"]]
    ranks = {ref: n for n, ref in enumerate(ordered)}
    by_name = {_words(row["canonical"]): row["canonical"] for row in outline["cast"]}
    labels = sorted(by_name.values(), key=lambda name: -len(_words(name)))
    confirmed = {name: set() for name in labels}
    for ref, observation in verified.items():
        if ref not in ranks or observation["id"] != ref:
            raise ValueError("Native name evidence must belong to the cited scene")
        if observation.get("kind") == "empty" or observation.get("uncertain", "").strip():
            continue
        for segment in _printed_segments(observation.get("cue", "")):
            if "?" in segment:
                continue
            for name in _matching_names(segment, labels):
                confirmed[name].add(ref)
    for note in editor_notes:
        for item in note.get("printed_names", []):
            ref = item["ref"]
            if ref not in ranks or ref not in note["refs"]:
                raise ValueError("An editor-verified printed name needs a real scene cited by the note")
            name = by_name.get(_words(item["name"]))
            if name:
                confirmed[name].add(ref)
    updated = []
    for person in outline["cast"]:
        extra = confirmed[person["canonical"]]
        intro = min(extra | {person["introduction_id"]}, key=ranks.get)
        refs = sorted(extra | set(person["refs"]), key=ranks.get)
        updated.append({**person, "introduction_id": intro, "refs": refs})
    return {**outline, "cast": sorted(updated, key=lambda person: ranks[person["introduction_id"]])}


def name_introduction_issues(outline, beats, manifest):
    """Flag names spoken before the pictured point. Evidence citations aid human review."""
    scene_ids = [s["id"] for chapter in manifest["chapters"] for s in chapter["scenes"]]
    ranks = {ref: i for i, ref in enumerate(scene_ids)}
    labels = {}
    for person in outline["cast"]:
        labels[person["canonical"]] = person["introduction_id"]
        labels.update(person["alias_introductions"])
    ordered_labels = sorted(labels, key=lambda name: -len(_words(name)))
    issues = []
    for beat in beats:
        scene = beat["id"]
        for name in _matching_names(beat["line"], ordered_labels):
            intro = labels[name]
            if ranks[scene] < ranks[intro]:
                issues.append({"beat_id": scene, "name": name, "introduction_id": intro,
                               "cited_in_beat": intro in beat.get("refs", [])})
    return issues


def build_outline(client, manifest, observations, out, workers):
    """Read each episode independently, then reconcile explicit names and timeline landmarks."""
    source = manifest["chapters"]
    if len({c["name"] for c in source}) != len(source):
        raise ValueError("Chapter names must be unique for the continuity index")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda ch: _chapter(client, ch, observations), source))
    chapters = {c["name"]: result for c, result in zip(source, results)}
    ranks = {s["id"]: n for n, s in enumerate(s for c in source for s in c["scenes"])}
    occurrences, links, arcs = {}, {}, {}
    for chapter, result in chapters.items():
        for beat in result["arc"]:
            for ref in beat["refs"]:
                arcs.setdefault((chapter, ref), beat)
        for person in result["people"]:
            name, ref = person["name"], person["id"]
            for label in [name, *person["aliases"]]:
                occurrences.setdefault(label, set()).add(ref)
            for alias in person["aliases"]:
                if alias != name:
                    links.setdefault(frozenset((name, alias)), set()).add(ref)
    brief = {"episodes": [{"chapter": name, "arc": result["arc"]} for name, result in chapters.items()],
             "names": list(occurrences), "explicit_links": [sorted(pair) for pair in links]}

    def check(data):
        if not isinstance(data.get("cast"), list) or not isinstance(data.get("chronology"), list):
            raise ValueError("Return cast and chronology arrays")
        used = set()
        for person in data["cast"]:
            name, aliases = person.get("canonical"), person.get("aliases")
            if name not in occurrences or not isinstance(aliases, list):
                raise ValueError("Use supplied canonical names and an aliases array")
            for label in [name, *aliases]:
                if label in used or label not in occurrences:
                    raise ValueError("Use each supplied label for at most one person")
                if label != name and frozenset((name, label)) not in links:
                    raise ValueError("Aliases need an explicit identity link")
                used.add(label)
        for mark in data["chronology"]:
            if (mark.get("chapter"), mark.get("ref")) not in arcs:
                raise ValueError("Each chronology marker must cite an arc in its own chapter")

    merged = client.ask("outline-cast", ULTRA, [{"role": "system", "content": MERGE_PROMPT},
                        {"role": "user", "content": _compact(brief)}], check, tokens=2100)
    cast = _cast_rows(merged["cast"], occurrences, links, ranks)
    timeline = {}
    for marker in merged["chronology"]:
        chapter = marker["chapter"]
        beat = arcs[chapter, marker["ref"]]
        latest = max(beat["refs"], key=ranks.get)
        timeline.setdefault((chapter, tuple(beat["refs"])), {"chapter": chapter, "through_id": latest, **beat})
    outline = {"verify_ids": [ref for result in results for ref in result["verify_ids"]],
               "chapters": chapters, "cast": cast,
               "chronology": sorted(timeline.values(), key=lambda row: ranks[row["through_id"]])}
    save_json(Path(out) / "outline.json", outline)
    return outline

def carry_threads(previous, opened, resolved):
    """Carry unresolved setups by their source refs, never by a guessed outcome."""
    pending = {item["id"]:item for item in previous if isinstance(item,dict) and "id" in item}
    for ref in resolved:
        pending.pop(ref,None)
    for item in opened:
        pending[item["id"]] = item
    return list(pending.values())[-24:]


def chapter_boundary(beats, observations):
    """Keep the last narration and what its final source actually establishes."""
    beat = beats[-1]
    ids = [ref for ref in dict.fromkeys([beat["id"], *beat["refs"]]) if ref in observations]
    return {"line":beat["line"], "scene":beat["id"], "evidence":[
        {"id":ref,"cue":observations[ref].get("cue","")[:240]} for ref in ids[:4]
    ]}
