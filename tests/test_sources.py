import io
import json
import os
import random
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from recap.sources import SourceError, WeebCentral, fetch_selected, list_chapters


class SourceAdaptersTest(unittest.TestCase):
    def test_public_reader_order_and_relative_urls(self):
        url = "https://weebcentral.com/series/EXAMPLE/story"
        html = "".join(f'<div x-data><a href="/chapters/{n}"><span class="flex"><span>'
                       f'Episode {n}</span></span></a></div>' for n in ("2", "1.5", "1"))
        with patch("recap.sources._get", return_value=Mock(content=html.encode())):
            chapters = WeebCentral.chapters(url)
        self.assertEqual([c.name for c in chapters], ["Episode 1", "Episode 1.5", "Episode 2"])
        fragment = b'<img src="/pages/a.png"><img src="/broken_image.png"><img src="/pages/b.png">'
        with patch("recap.sources._get", return_value=Mock(content=fragment)):
            self.assertEqual(WeebCentral.images(chapters[0]),
                             ["https://weebcentral.com/pages/a.png", "https://weebcentral.com/pages/b.png"])

    def test_explicit_mirror_fallback_and_duplicate_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            mirror = Path(tmp) / "mirror"
            ep = mirror / "Episode 1"
            ep.mkdir(parents=True)
            Image.new("RGB", (14, 18), "white").save(ep/"10.png")
            Image.new("RGB", (14, 19), "green").save(ep/"2.png")
            (mirror/"Episode 1.pdf").write_bytes(b"ignored duplicate")
            cfg = {"url": "https://weebcentral.com/series/EXAMPLE/story", "local_mirror": str(mirror)}
            with patch("recap.sources._get", side_effect=SourceError("HTTP 403")):
                chapters = list_chapters(cfg, Path(tmp)/"cache")
            result = fetch_selected(cfg, Path(tmp)/"cache", chapters)
            pages = sorted(result.glob("*/*.png"), key=lambda p: int(p.stem))
            self.assertEqual(len(pages), 2)
            with Image.open(pages[0]) as first:
                self.assertEqual(first.size, (14, 19))
            self.assertEqual(fetch_selected(cfg, Path(tmp)/"cache", chapters), result)
            with patch("recap.sources._get", side_effect=SourceError("HTTP 403")), self.assertRaisesRegex(SourceError, "403"):
                list_chapters({"url": cfg["url"]}, Path(tmp)/"fresh")

    def test_live_https_manifest_and_interrupted_page_range_resume(self):
        executable = shutil.which("openssl")
        if not executable:
            git_openssl = Path(os.environ.get("ProgramFiles", "")) / "Git/usr/bin/openssl.exe"
            if git_openssl.is_file():
                executable = str(git_openssl)
        if not executable:
            self.skipTest("OpenSSL command is required for the local HTTPS fixture")
        png = io.BytesIO()
        random_image = random.Random(32).randbytes(160*360*3)
        Image.frombytes("RGB", (160, 360), random_image).save(png, "PNG")
        payload = png.getvalue()
        ranges = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == "/series.json":
                    data = json.dumps({"chapters": [{"name": "Episode 1", "pages": ["/scan.png"]}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                received = self.headers.get("Range")
                ranges.append(received)
                start = int(received[6:-1]) if received else 0
                self.send_response(206 if received else 200)
                if received:
                    self.send_header("Content-Range", f"bytes {start}-{len(payload)-1}/{len(payload)}")
                self.send_header("ETag", '"fixture-v1"')
                self.send_header("Content-Length", str(len(payload)-start))
                self.end_headers()
                if len(ranges) == 1:
                    self.wfile.write(payload[:72000])
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_WR)
                else:
                    self.wfile.write(payload[start:])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cert, key = root/"cert.pem", root/"key.pem"
            subprocess.run([executable, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
                            "-addext", "subjectAltName=DNS:localhost"], capture_output=True, check=True)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": str(cert), "NO_PROXY": "localhost,127.0.0.1"}):
                    config = {"url": f"https://localhost:{server.server_port}/series.json"}
                    chapters = list_chapters(config, root/"cache")
                    view = fetch_selected(config, root/"cache", chapters)
                    self.assertEqual(next(view.glob("*/*.png")).read_bytes(), payload)
                    self.assertEqual(ranges, [None, "bytes=65536-"])
                    self.assertEqual(fetch_selected(config, root/"cache", chapters), view)
                    self.assertEqual(len(ranges), 2)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
