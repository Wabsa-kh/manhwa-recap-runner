import tempfile
import unittest
from unittest.mock import Mock, patch

from recap.nim import NIM, OMNI, SplitInput


class GroupedReadingTest(unittest.TestCase):
    def test_group_with_two_objects_retries_individuals_without_eight_requests(self):
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": '{} {}'}}]}
        with tempfile.TemporaryDirectory() as tmp, patch("recap.nim.get_key", return_value="test"), \
                patch("recap.nim.requests.post", return_value=response) as post:
            with self.assertRaises(SplitInput):
                NIM(tmp).ask("vision", OMNI, [{"role": "user", "content": "Read both."}],
                             lambda result: None, can_split=True)
            post.assert_called_once()
