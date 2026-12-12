import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from recap.continuity import _cast_rows, build_outline, name_introduction_issues, visible_cast


class StubClient:
    def __init__(self, edit=None):
        self.edit = edit
        self.stages = []

    def ask(self, stage, model, messages, check, **kwargs):
        self.stages.append(stage)
        context = json.loads(messages[-1]["content"])
        if stage == "outline-chapter":
            chapter = context["chapter"]
            ids = [r[0] for r in context["evidence"]]
            who = [{"name": "Finch", "id": ids[0], "aliases": []}]
            if chapter == "Two":
                who = [{"name": "Kea", "id": ids[0], "aliases": ["Finch"]},
                       {"name": "Sif", "id": ids[1], "aliases": []}]
            result = {"verify_ids": list(reversed(ids)), "people": who,
                      "arc": [{"fact": "A contest is announced.", "status": "reported", "refs": [ids[-1]]},
                              {"fact": "Earlier at the gate.", "status": "observed", "refs": [ids[0]]}]}
        else:
            self.brief = context
            result = {"cast": [{"canonical": "Kea", "aliases": ["Finch"]},
                               {"canonical": "Sif", "aliases": []}],
                      "chronology": [{"chapter": "Two", "ref": "d"},
                                     {"chapter": "One", "ref": "a"}]}
        if self.edit:
            self.edit(stage, result)
        check(result)
        return result


def fixture():
    groups = {"One": ("a", "b", "c"), "Two": ("d", "e", "f")}
    manifest = {"chapters": [{"name": k, "scenes": [{"id": s} for s in ids]} for k, ids in groups.items()]}
    captions = ["They call her Finch.", "The gate opens.", "The contest starts.",
                "Kea is identified as Finch.", "Sif gives a signal.", "Everyone enters."]
    obs = {ref: {"id": ref, "kind": "story", "event": cap, "cue": cap, "uncertain": ""}
           for ref, cap in zip("abcdef", captions)}
    return manifest, obs


class ContinuityTests(unittest.TestCase):
    def test_scoped_cast_and_grounded_timeline(self):
        manifest, obs = fixture()
        client = StubClient()
        with TemporaryDirectory() as temp:
            result = build_outline(client, manifest, obs, Path(temp), 2)
            self.assertEqual(result, json.loads((Path(temp) / "outline.json").read_text()))
        self.assertEqual(result["verify_ids"], list("abcdef"))
        self.assertEqual([row["through_id"] for row in result["chronology"]], ["a", "d"])
        self.assertEqual(result["chapters"]["One"]["arc"][0]["refs"], ["a"])
        self.assertEqual(result["chapters"]["One"]["people"][0]["name"], "Finch")
        self.assertEqual(visible_cast(result, "abc"), [])
        after = visible_cast(result, "abcd")
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0]["canonical"], "Kea")
        self.assertEqual(after[0]["aliases"], ["Finch"])
        self.assertEqual(after[0]["refs"], ["d"])
        self.assertEqual(len(visible_cast(result, "abcde")), 2)
        self.assertCountEqual(client.stages, ["outline-chapter", "outline-chapter", "outline-cast"])
        self.assertNotIn("evidence", client.brief)

    def test_rejects_wrong_scene_references_and_unconfirmed_merges(self):
        def foreign_ref(stage, result):
            if stage == "outline-chapter":
                result["arc"][0]["refs"] = ["foreign"]

        def early_name(stage, result):
            if stage == "outline-chapter":
                result["people"][0]["name"] = "Unseen"

        def unlinked_identity(stage, result):
            if stage == "outline-cast":
                result["cast"] = [{"canonical": "Kea", "aliases": ["Sif"]}]

        def wrong_chapter(stage, result):
            if stage == "outline-cast":
                result["chronology"] = [{"chapter": "One", "ref": "f"}]

        for edit in (foreign_ref, early_name, unlinked_identity, wrong_chapter):
            with self.subTest(edit=edit.__name__), TemporaryDirectory() as temp:
                with self.assertRaises(ValueError):
                    build_outline(StubClient(edit), *fixture(), Path(temp), 1)
                self.assertFalse((Path(temp) / "outline.json").exists())

    def test_alias_revealed_later_stays_hidden(self):
        outline = {"cast": [{"canonical": "Kea", "introduction_id": "a", "refs": ["a", "c"],
                            "aliases": ["Finch"], "alias_introductions": {"Finch": "c"}}]}
        before = visible_cast(outline, ["a", "b"])[0]
        self.assertEqual(before["canonical"], "Kea")
        self.assertEqual(before["aliases"], [])
        self.assertEqual(before["alias_introductions"], {})
        self.assertEqual(before["refs"], ["a"])

    def test_cast_folds_typographic_variants_without_losing_evidence(self):
        entries = [{"canonical": label, "aliases": []} for label in
                   ["HYEONU KIM", "Hyeonu  Kim", "Hyeonu", "GUK–YEON", "Guk-Yeon", "LEE MIN"]]
        labels = ["HYEONU KIM", "Hyeonu  Kim", "Hyeonu", "GUK–YEON", "Guk-Yeon", "LEE MIN"]
        occurrences = {label: {ref} for label, ref in zip(labels, "abcdef")}
        cast = _cast_rows(entries, occurrences, {}, {ref: i for i, ref in enumerate("abcdef")})
        self.assertEqual([p["canonical"] for p in cast], ["Hyeonu Kim", "Hyeonu", "Guk-Yeon", "Lee Min"])
        self.assertEqual(cast[0]["introduction_id"], "a")
        self.assertEqual(cast[0]["refs"], ["a", "b"])
        self.assertEqual(cast[2]["refs"], ["d", "e"])

    def test_name_introduction_audit_orders_by_manifest_and_prefers_complete_names(self):
        manifest, _ = fixture()
        cast = [{"canonical": "Hyeonu Kim", "introduction_id": "d", "alias_introductions": {"Finch": "e"}},
                {"canonical": "Hyeonu", "introduction_id": "c", "alias_introductions": {}}]
        beats = [{"id": "a", "refs": ["a", "d"], "line": "HYEONU KIM sees a bird."},
                 {"id": "c", "refs": ["c"], "line": "An observer calls him 'Hyeonu'."},
                 {"id": "d", "refs": ["d"], "line": "Hyeonu Kim writes FINCHER on the board."},
                 {"id": "d", "refs": ["d"], "line": "His friends call him Finch."}]
        issues = name_introduction_issues({"cast": cast}, beats, manifest)
        self.assertEqual(issues, [{"beat_id": "a", "name": "Hyeonu Kim", "introduction_id": "d", "cited_in_beat": True},
                                  {"beat_id": "d", "name": "Finch", "introduction_id": "e", "cited_in_beat": False}])


if __name__ == "__main__":
    unittest.main()
