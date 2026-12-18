"""Automated tests for DiskLens scanner and HTTP API."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request

from scanner import DiskScanner
from server import _is_protected_path, create_server


class DiskLensTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(
            prefix="_test_tmp_",
            dir=os.path.dirname(os.path.abspath(__file__)),
        )
        root = self.tmp.name
        sub_a = os.path.join(root, "videos")
        sub_b = os.path.join(root, "docs", "nested")
        os.makedirs(sub_a, exist_ok=True)
        os.makedirs(sub_b, exist_ok=True)

        self.files = {
            "movie.mp4": (sub_a, 5000),
            "archive.zip": (root, 3200),
            "report.pdf": (sub_b, 1200),
            "notes.txt": (sub_b, 150),
            "empty.log": (root, 0),
        }
        for fname, (folder, size) in self.files.items():
            with open(os.path.join(folder, fname), "wb") as f:
                f.write(b"x" * size)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _wait_scan(self, scanner: DiskScanner) -> dict:
        deadline = time.time() + 5.0
        while time.time() < deadline:
            st = scanner.get_status()
            if st["status"] == "completed":
                return st
            time.sleep(0.05)
        self.fail("Scan did not complete in time")

    def test_scanner_orders_heaviest_to_lightest(self) -> None:
        scanner = DiskScanner()
        ok, _ = scanner.start_scan([self.tmp.name])
        self.assertTrue(ok)
        status = self._wait_scan(scanner)

        summary = status["summary"]
        self.assertEqual(status["progress"]["progress_percent"], 100.0)
        self.assertEqual(summary["total_files"], 5)
        self.assertEqual(summary["total_bytes"], 5000 + 3200 + 1200 + 150)
        self.assertEqual(summary["largest_file"]["name"], "movie.mp4")

        res = scanner.query_files(offset=0, limit=10)
        names = [item["name"] for item in res["items"]]
        self.assertEqual(
            names,
            ["movie.mp4", "archive.zip", "report.pdf", "notes.txt", "empty.log"],
        )

    def test_filters_and_folder_aggregation(self) -> None:
        scanner = DiskScanner()
        scanner.start_scan([self.tmp.name])
        self._wait_scan(scanner)

        videos = scanner.query_files(category="video")
        self.assertEqual(videos["total_matched"], 1)
        self.assertEqual(videos["items"][0]["name"], "movie.mp4")

        big = scanner.query_files(min_size=2000)
        self.assertEqual([i["name"] for i in big["items"]], ["movie.mp4", "archive.zip"])

        folders = scanner.query_folders(self.tmp.name)
        folder_sizes = {f["name"]: f["total_bytes"] for f in folders["folders"]}
        self.assertEqual(folder_sizes["videos"], 5000)
        self.assertEqual(folder_sizes["docs"], 1350)

    def test_protected_path_guard(self) -> None:
        self.assertTrue(_is_protected_path(r"C:\Windows\System32\notepad.exe"))
        self.assertTrue(_is_protected_path(r"C:\Program Files\App\app.exe"))
        self.assertFalse(_is_protected_path(r"C:\Users\ExampleUser\Downloads\big.iso"))

    def test_unnecessary_files_detection(self) -> None:
        root = self.tmp.name
        cache_dir = os.path.join(root, "App", "Cache")
        pycache_dir = os.path.join(root, "__pycache__")
        dl_dir = os.path.join(root, "Downloads")
        win_dir = os.path.join(root, "Windows", "Temp")
        os.makedirs(cache_dir, exist_ok=True)
        os.makedirs(pycache_dir, exist_ok=True)
        os.makedirs(dl_dir, exist_ok=True)
        os.makedirs(win_dir, exist_ok=True)

        with open(os.path.join(cache_dir, "data_0.bin"), "wb") as f:
            f.write(b"a" * 4000)
        with open(os.path.join(pycache_dir, "mod.cpython-312.pyc"), "wb") as f:
            f.write(b"b" * 900)
        with open(os.path.join(root, "old_backup.tmp"), "wb") as f:
            f.write(b"c" * 2000)
        installer_path = os.path.join(dl_dir, "setup.exe")
        with open(installer_path, "wb") as f:
            f.write(b"d" * 1024)
        # Set mtime to 45 days ago so installer is flagged for review
        old_ts = time.time() - (45 * 86400)
        os.utime(installer_path, (old_ts, old_ts))

        scanner = DiskScanner()
        scanner.start_scan([root])
        status = self._wait_scan(scanner)
        junk_summary = status["summary"]["junk_summary"]
        self.assertEqual(junk_summary["total_files"], 4)
        self.assertEqual(junk_summary["safe_files"], 3)

        junk_all = scanner.query_junk(limit=20)
        names = [it["name"] for it in junk_all["items"]]
        self.assertEqual(names, ["data_0.bin", "old_backup.tmp", "setup.exe", "mod.cpython-312.pyc"])

        safe_only = scanner.query_junk(safety="safe", limit=20)
        self.assertEqual(safe_only["total_matched"], 3)

        review_only = scanner.query_junk(safety="review", limit=20)
        self.assertEqual(review_only["total_matched"], 1)
        self.assertEqual(review_only["items"][0]["name"], "setup.exe")

    def test_http_server_endpoints(self) -> None:
        scanner = DiskScanner()
        server = create_server(host="127.0.0.1", port=0, scanner=scanner)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{port}"
            with opener.open(f"{base}/") as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("DiskLens", html)

            with opener.open(f"{base}/styles.css") as resp:
                self.assertEqual(resp.status, 200)
            with opener.open(f"{base}/app.js") as resp:
                self.assertEqual(resp.status, 200)

            with opener.open(f"{base}/api/drives") as resp:
                drives_data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("drives", drives_data)
                self.assertIn("quick_folders", drives_data)

            req = urllib.request.Request(
                f"{base}/api/scan",
                data=json.dumps({"targets": [self.tmp.name]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["ok"])

            self._wait_scan(scanner)

            with opener.open(f"{base}/api/files?limit=2") as resp:
                files_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(files_data["total_matched"], 5)
                self.assertEqual(len(files_data["items"]), 2)
                self.assertEqual(files_data["items"][0]["name"], "movie.mp4")

            with opener.open(f"{base}/api/folders") as resp:
                folders_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(folders_data["folders"]), 1)

            with opener.open(f"{base}/api/treemap?limit=10") as resp:
                tm_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(tm_data["top_files"][0]["name"], "movie.mp4")

            with opener.open(f"{base}/api/junk?limit=10") as resp:
                junk_data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("items", junk_data)

            batch_req = urllib.request.Request(
                f"{base}/api/trash-batch",
                data=json.dumps({"paths": [r"C:\Windows\System32\notepad.exe"]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(batch_req) as resp:
                batch_data = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(batch_data["ok"])
                self.assertEqual(batch_data["removed_count"], 0)
                self.assertEqual(batch_data["failed_count"], 1)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
