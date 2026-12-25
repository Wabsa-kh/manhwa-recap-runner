import json
import unittest
from unittest.mock import Mock, patch

from recap.google import DRAFT_SCHEMA, Gemini, OMNI, ULTRA, draft_schema
from recap.nim import TemporaryServiceLimit
from recap.story import draft_scenes


class SceneDraftTest(unittest.TestCase):
    def test_draft_schema_limits_picture_and_reference_ids(self):
        schema = draft_schema(json.dumps({"current_evidence": [
            {"id": "panel", "usable_picture": True}, {"id": "caption", "usable_picture": False},
        ]}))
        beat = schema["properties"]["beats"]["items"]["properties"]
        self.assertEqual(beat["id"]["enum"], ["panel"])
        self.assertEqual(beat["refs"]["items"]["enum"], ["panel", "caption"])
        self.assertNotIn("enum", DRAFT_SCHEMA["properties"]["beats"]["items"]["properties"]["id"])

    def test_sections_keep_chronology_and_carry_a_spoken_bridge(self):
        rows = [{"id": f"s{i:02}", "picture_key": f"art{i:02}", "usable_picture": True}
                for i in range(40)]
        context = {"current_evidence": rows, "provisional_arc": [], "editor_checked_facts": [],
                   "previous_narration": ["An earlier line."]}
        requests = []

        def read(stage, model, messages, validate, *, tokens):
            self.assertEqual(stage, "draft-scene")
            self.assertEqual(tokens, 1400)
            packet = json.loads(messages[1]["content"])
            requests.append(packet)
            picture = packet["current_evidence"][0]["id"]
            result = {"beats": [{"id": picture, "line": "The action continued.", "refs": [picture]}],
                      "memory": []}
            validate(result)
            return result

        final = draft_scenes(Mock(ask=read), context, "Keep citations.", 9, 180, lambda result: None)
        self.assertEqual(len(requests), 3)
        self.assertEqual([row for packet in requests for row in packet["current_evidence"]], rows)
        self.assertEqual(requests[1]["previous_narration"], ["The action continued."])
        self.assertEqual([beat["id"] for beat in final["beats"]], ["s00", "s13", "s26"])

    def test_transient_draft_failure_retries_and_then_uses_cache(self):
        import tempfile

        success = Mock(status_code=200, ok=True)
        success.json.return_value = {"candidates": [{"content": {"parts": [{"text": '{"beats": []}'}]}}]}
        with tempfile.TemporaryDirectory() as folder, patch("recap.google.time.sleep") as sleep, patch(
            "recap.google.post", side_effect=[Mock(status_code=503), TemporaryServiceLimit("timeout"), success]
        ) as post:
            client = Gemini(folder)
            for _ in range(2):
                self.assertEqual(client.ask("draft-scene", ULTRA, [{"role": "user", "content": "Draft."}],
                                           lambda result: None), {"beats": []})
            self.assertEqual(post.call_count, 3)
            self.assertEqual([call.args[1] for call in post.call_args_list], [ULTRA, OMNI, OMNI])
            self.assertEqual(post.call_args.args[2]["generationConfig"]["responseJsonSchema"], DRAFT_SCHEMA)
            self.assertEqual([call["model"] for call in client.calls], [OMNI, OMNI])
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [3, 12])
