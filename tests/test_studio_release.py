import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from recap.progress import read, report
from recap.release import publish, upload_url


class StudioReleaseTests(unittest.TestCase):
    def test_progress_keeps_the_measured_stage_and_resets_for_a_new_volume(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"progress.json"
            with patch.dict("os.environ",{"RECAP_PROGRESS_FILE":str(path)}):
                report("download",volume="chapters-0001-0001")
                report("read")
                report("narrate",current=3,total=10)
                snapshot = read(path)
                self.assertEqual(snapshot["stages"]["read"]["state"],"done")
                self.assertEqual(snapshot["stages"]["narrate"]["current"],3)
                report("download",volume="chapters-0002-0002")
            self.assertEqual(set(read(path)["stages"]),{"download"})

    def test_upload_resumes_from_server_offset_and_reuses_verified_video(self):
        def response(code, *, headers=None, body=None):
            mock = Mock(status_code=code, headers=headers or {})
            mock.json.return_value = body or {}
            return mock

        channel = "channel"
        location = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=example"
        channel_result = response(200,body={"items":[{"id":channel}]})
        video_result = response(200,body={"items":[{"snippet":{"channelId":channel},
            "status":{"privacyStatus":"private"},"processingDetails":{"processingStatus":"succeeded"}}]})
        client = Mock()
        client.get.side_effect = [channel_result,video_result,channel_result,video_result]
        client.post.return_value = response(200,headers={"Location":location})
        client.put.side_effect = [response(308,headers={"Range":"bytes=0-2"}),
                                  response(201,body={"id":"abcdefghijk"})]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            media,receipt = root/"video.mp4",root/"release.json"
            media.write_bytes(b"abcdef")
            snapshots = []
            def checkpoint(path):
                snapshots.append(json.loads(path.read_text(encoding="utf-8")))

            result = publish(media,receipt,channel,"Title","Description",client,checkpoint)
            self.assertTrue(result["verified_private"])
            self.assertEqual(client.put.call_args.kwargs["data"],b"def")
            self.assertEqual(snapshots[1]["session"],location)
            publish(media,receipt,channel,"Title","Description",client,checkpoint)
            self.assertEqual(client.post.call_count,1)
            self.assertEqual(client.put.call_count,2)

    def test_upload_rejects_other_hosts(self):
        with self.assertRaises(ValueError):
            upload_url("https://www.googleapis.com.example.org/upload/youtube/v3/videos")
