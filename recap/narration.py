"""Final read-aloud edit, using the existing picture cut and checked facts."""
import json
from pathlib import Path

from .google import Gemini, ULTRA
from .nim import save_json
from .pacing import word_count


PROMPT = """Write the voice-over people will actually hear. A friend is telling the story in plain
third-person past tense. Name the person, say what they did, then what happened. Prefer everyday
verbs and contractions. Keep each sentence short. Put a full stop between actions. Drop hype,
swearing, poetic language, semicolons, chapter introductions and repeated explanations. Occasionally
use a short quote only if the exact words are visible in the evidence.

The pictures already tell part of the story. Skip visible gestures and scenery unless they
change what happens. Say what someone asked, what they learned, why an action mattered when
the source gives a reason, or what changed afterward. Leave room for a visual reveal.

Apply the opening and closing guidance only to opening_id and closing_id.
Opening: give the viewer a person, a situation, and a concrete change. "One day" is fine
when the source plainly begins with an incident; use it at most once. A specific time,
place or ordinary routine can do the same job. For a later part, briefly connect to the
last confirmed event and continue from there. Never tell a twist before it appears.
Use cause and consequence where the source supports it. Give a turning point space for
one extra detail or reaction. Let connective moments go by quickly.
Tell a scene through what the character wanted, the obstacle they met, and the
choice they made when those beats are in the evidence. Build tension by holding
back the payoff until the picture reveals it. Vary the rhythm: a short line can
land the surprise; a longer line can explain a meaningful tradeoff. Leave facial
expressions to the art unless the character says what they feel.
Closing: complete the last shown action and give its immediate result or consequence
room to land. If the source leaves something open, describe the position the characters
are actually in. Never guess the next scene. The subscribe message and sign-off are
handled separately. Do not add either to the story.

Each supplied beat needs one line for its picture. Facts in editor notes override the draft.
Use the visible cues to settle names, numbers, who acted, whether the result was shown, and when.
Never turn a wager into a win, a promise into an escape, or an unstarted test into a score.
When a fact is uncertain, use the visible action instead. Keep the order, do not invent details,
and connect adjacent lines naturally. Aim for the supplied word budget. Return JSON only as
{"lines":{"exact beat id":"One or two plain spoken sentences."}}."""


def finish_voice(client, beats, observations, verified, notes, target_words=None, *, previous=()):
    """Edit spoken lines in place; visual choices and citations remain associated with each beat."""
    total = len(beats)
    for start in range(0, total, 30):
        group = beats[start:start+30]
        ids = [b["id"] for b in group]
        chapter_ids = {i.partition("-")[0] for i in ids}
        submitted = []
        for beat in group:
            refs = list(dict.fromkeys([beat["id"], *beat["refs"]]))
            cues = [observations[r]["cue"][:190] for r in refs if r in observations]
            submitted.append([beat["id"], beat["line"], cues])
        brief = {
            "words": round((target_words or total*18)*len(group)/total),
            "previous": [b["line"] for b in beats[max(0,start-2):start]] or list(previous)[-2:],
            "opening_id": ids[0] if start == 0 else None,
            "closing_id": ids[-1] if start+len(group) == total else None,
            "beats": submitted,
            "editor_notes": [n["note"] for n in notes if any(
                r.partition("-")[0] in chapter_ids for r in n["refs"])],
            "checked_cues": [[r, obs["cue"][:190]] for r, obs in verified.items()
                             if r.partition("-")[0] in chapter_ids],
        }

        def validate(result):
            lines = result.get("lines")
            if not isinstance(lines, dict) or set(lines) != set(ids):
                raise ValueError("Return one voice-over line for every supplied beat ID")
            for sid, line in lines.items():
                if not isinstance(line, str) or not 3 <= word_count(line) <= 52:
                    raise ValueError(f"{sid} requires 3 to 52 spoken words")

        response = client.ask("spoken-edit", ULTRA, [
            {"role":"system", "content":PROMPT},
            {"role":"user", "content":json.dumps(brief, ensure_ascii=False, separators=(",", ":"))},
        ], validate, tokens=min(7600, 160+len(group)*110))
        for beat in group:
            beat["line"] = response["lines"][beat["id"]].strip()
        # A short, separate pass sees only the final wording and its sources.
        # This catches changes in agency or outcome introduced by the voice edit.
        final = dict(brief)
        final["beats"] = [[beat["id"], beat["line"], row[2]]
                          for beat, row in zip(group, submitted)]
        def check_corrections(result):
            changes = result.get("corrections")
            if not isinstance(changes, dict) or set(changes).difference(ids):
                raise ValueError("corrections must map affected supplied IDs to corrected lines")
            for sid, line in changes.items():
                if not isinstance(line, str) or not 3 <= word_count(line) <= 52:
                    raise ValueError(f"{sid} needs a short corrected line")

        audit = client.ask("spoken-fact-check", ULTRA, [
            {"role":"system", "content":
             "Check each spoken line for factual contradictions. Read editor_notes first. "
             "Identify WHO performed the action or thought the thought. Check whether the "
             "result happened in this scene, was only promised, or was merely a wager. "
             "If someone still needs one more clear, freedom is only promised. A character "
             "worrying about repairs is not proof of a payment. Correct wrong speakers, "
             "premature outcomes, invented rewards and unsupported numbers. When evidence "
             "is ambiguous, state only what the panel shows. Keep all other lines intact. "
             'Return JSON {"corrections":{"affected beat ID":"plain past-tense replacement"}}. '
             'If correct, return {"corrections":{}}.'},
            {"role":"user", "content":json.dumps(final, ensure_ascii=False, separators=(",", ":"))},
        ], check_corrections, tokens=min(4000, 200+len(group)*70))
        for beat in group:
            if beat["id"] in audit["corrections"]:
                beat["line"] = audit["corrections"][beat["id"]].strip()


def edit_saved(folder):
    from .story import write_readthrough
    out = Path(folder)
    def read(name):
        return json.loads((out / name).read_text(encoding="utf-8-sig"))
    story = read("story.json")
    checked = read("native-checks.json")
    obs = {r["id"]: r for r in read("observations.json")}
    obs.update(checked)
    notes = read("editor-notes.json") if (out/"editor-notes.json").exists() else []
    finish_voice(Gemini(out/"cache"), story["beats"], obs, checked, notes, story.get("target_words"))
    story["words"] = sum(word_count(b["line"]) for b in story["beats"])
    save_json(out/"story.json", story)
    if (out/"series-state.json").exists():
        state = read("series-state.json")
        state["last_lines"] = [b["line"] for b in story["beats"][-3:]]
        save_json(out/"series-state.json", state)
    write_readthrough(out, story, obs)


if __name__ == "__main__":
    import sys
    edit_saved(sys.argv[1])
