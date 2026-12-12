from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

import requests

from recap.desktop import Queue, handler


class DesktopTest(unittest.TestCase):
    def test_queue_controls_are_local_and_persisted(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            queue = Queue(root)
            with ThreadingHTTPServer(("127.0.0.1", 0), handler(queue, "local-control-token")) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    url = f"http://127.0.0.1:{server.server_port}"
                    self.assertIn("Manhwa Recap Studio", requests.get(url, timeout=3).text)
                    job = {"mode": "folder", "source": scratch, "last": 3, "narrate": False}
                    self.assertEqual(requests.post(url+"/api/queue", json=job, timeout=3).status_code, 403)
                    token = {"X-Recap-Control": "local-control-token"}
                    self.assertTrue(requests.post(url+"/api/queue", headers=token, json=job, timeout=3).ok)
                    self.assertEqual(requests.post(url+"/api/queue", headers=token, json=job, timeout=3).status_code, 400)
                    row = requests.get(url+"/api/status", timeout=3).json()["jobs"][0]
                    self.assertEqual(row["status"], "Queued")
                    control = {"id":row["id"], "action":"pause"}
                    self.assertTrue(requests.post(url+"/api/control", headers=token, json=control, timeout=3).ok)
                    self.assertEqual(json.loads((root/"queue.json").read_text())[0]["status"], "Paused")
                    self.assertEqual(Queue(root).jobs[0]["status"], "Paused")
                finally:
                    server.shutdown()
                    worker.join(3)
