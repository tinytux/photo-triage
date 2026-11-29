import hashlib
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import publish
from app.main import create_app


class TrashTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.archive = self.root / "years"
        self.year = self.archive / "2026"
        self.year.mkdir(parents=True)
        self.source = self.root / "source"
        self.source.mkdir()
        self.state = self.root / "state"
        self.name = "IMG_20260920.jpg"
        self.path = self.year / self.name
        self.original = self.source / self.name
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=1",
                        "-frames:v", "1", "-threads", "1", str(self.original)], check=True)
        self.digest = hashlib.sha256(self.original.read_bytes()).hexdigest()
        self.mtime = 1760000000123456789
        os.utime(self.original, ns=(self.mtime, self.mtime))

    def client(self):
        return TestClient(create_app(self.root, sources=[self.source], state=self.state, archive=self.archive))

    def wait_scan(self, api):
        deadline = monotonic() + 30
        while api.get("/api/scan").json()["running"]:
            if monotonic() > deadline:
                self.fail("Scan timed out")
            sleep(.02)

    def remove_args(self, api):
        item = next(i for i in api.get("/api/albums?year=2026").json()["items"] if i["name"] == self.name)
        return {"name": self.name, "v": item["version"]}

    def test_interrupted_legacy_move_and_restore(self):
        self.path.write_bytes(self.original.read_bytes())
        os.utime(self.path, ns=(self.mtime, self.mtime))
        sidecar = self.path.with_suffix(".xmp")
        xmp = publish.sidecar(5, True)
        sidecar.write_bytes(xmp)
        install = publish.install

        def interrupt_move(source, destination):
            if source == sidecar:
                raise OSError("simulated shutdown")
            install(source, destination)

        with self.client() as api:
            self.wait_scan(api)
            self.assertEqual(len(api.get("/api/inbox").json()["items"]), 1)
            args = self.remove_args(api)
            with patch("app.publish.install", side_effect=interrupt_move):
                self.assertEqual(api.post("/api/albums/2026/trash", params=args).status_code, 409)
            self.assertFalse(self.path.exists())
            self.assertTrue(sidecar.exists())
            self.assertTrue(self.original.exists())
            [entry] = api.get("/api/trash").json()
            self.assertEqual(entry["status"], "moving")
            self.assertEqual(api.post("/api/trash/empty", json={"items": [entry["id"]]}).status_code, 409)
            journal = json.loads((self.state / "trash" / (entry["id"] + ".json")).read_text())
            self.assertEqual(journal["hash"], self.digest)

        self.original.rename(self.source / "renamed.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.source / "renamed.jpg"), "-q:v", "19",
                        "-threads", "1", str(self.source / "recompressed.jpg")], check=True)
        with self.client() as api:
            self.wait_scan(api)
            self.assertEqual([i["name"] for i in api.get("/api/inbox").json()["items"]], ["recompressed.jpg"])
            self.assertEqual(api.post("/api/albums/2026/trash", params=args).json()["status"], "trashed")
            self.assertEqual(api.post("/api/albums/2026/trash", params=args).json()["status"], "trashed")
            self.assertFalse(sidecar.exists())
            url = f"/api/trash/{entry['id']}/restore"

            def interrupt_restore(source, destination):
                if destination == self.path:
                    raise OSError("simulated shutdown")
                install(source, destination)

            with patch("app.publish.install", side_effect=interrupt_restore):
                self.assertEqual(api.post(url).status_code, 409)
            self.assertTrue(sidecar.exists())
            self.assertFalse(self.path.exists())
        self.path.write_bytes(b"user file occupying the original name")
        with self.client() as api:
            self.wait_scan(api)
            self.assertEqual(api.get("/api/trash").json()[0]["status"], "restoring")
            result = api.post(url)
            self.assertEqual(result.status_code, 200, result.text)
            target = self.year / result.json()["name"]
            self.assertNotEqual(target, self.path)
            self.assertEqual(self.path.read_bytes(), b"user file occupying the original name")
            self.assertEqual(target.read_bytes(), (self.source / "renamed.jpg").read_bytes())
            self.assertEqual(target.stat().st_mtime_ns, self.mtime)
            self.assertEqual(target.with_suffix(".xmp").read_bytes(), xmp)
            self.assertFalse(sidecar.exists())
            self.assertEqual(api.get("/api/trash").json(), [])
            target.unlink()
            self.assertEqual(api.post(url).status_code, 200)
            self.assertFalse(target.exists())

    def test_published_item_and_shared_legacy_sidecar(self):
        with self.client() as api:
            self.wait_scan(api)
            session = api.post("/api/reviews", json={"first":"2026-09-20","last":"2026-09-20","count":1}).json()
            publication = "/api/reviews/" + session["id"] + "/publication"
            token = api.get(publication).json()["token"]
            api.post(publication, json={"token":token}).raise_for_status()
            appended = Path(str(self.path) + ".xmp")
            saved = appended.read_bytes()
            receipt = (self.state / "history" / (self.digest + ".json")).read_bytes()
            args = self.remove_args(api)
            api.post("/api/albums/2026/trash", params=args).raise_for_status()
            api.post(publication, json={"token":token}).raise_for_status()
            self.assertFalse(self.path.exists())
            self.assertFalse(appended.exists())
            api.post("/api/trash/" + args["v"] + "/restore").raise_for_status()
            self.assertEqual(appended.read_bytes(), saved)
            self.assertEqual((self.state / "history" / (self.digest + ".json")).read_bytes(), receipt)

            shared = self.path.with_suffix(".xmp")
            appended.rename(shared)
            self.path.with_suffix(".mp4").write_bytes(b"second asset")
            args = self.remove_args(api)
            api.post("/api/albums/2026/trash", params=args).raise_for_status()
            self.assertEqual(shared.read_bytes(), saved)
            shared.write_bytes(b"new metadata for other media")
            api.post("/api/trash/" + args["v"] + "/restore").raise_for_status()
            self.assertEqual(appended.read_bytes(), saved)
            self.assertEqual(shared.read_bytes(), b"new metadata for other media")

    def test_empty_trash_resumes_and_only_purges_confirmed_items(self):
        self.path.write_bytes(self.original.read_bytes())
        self.path.with_suffix(".xmp").write_bytes(publish.sidecar(3, True))
        with self.client() as api:
            self.wait_scan(api)
            args = self.remove_args(api)
            api.post("/api/albums/2026/trash", params=args).raise_for_status()
            token = args["v"]
            selection = {"items": [token]}
            storage = self.archive / ".pt2-trash" / token

            def interrupt_cleanup(directory, record):
                (directory / "media").unlink()
                raise OSError("simulated shutdown")

            with patch("app.trash.ArchiveTrash.cleanup", side_effect=interrupt_cleanup):
                self.assertEqual(api.post("/api/trash/empty", json=selection).status_code, 409)
            self.assertTrue((storage / "stem").exists())

        self.original.rename(self.source / "renamed.jpg")
        with self.client() as api:
            self.wait_scan(api)
            self.assertEqual(api.get("/api/trash").json()[0]["status"], "purging")
            restore = f"/api/trash/{token}/restore"
            self.assertEqual(api.post(restore).status_code, 409)
            self.path.write_bytes(b"a later asset occupying the same filename")
            later = self.remove_args(api)
            api.post("/api/albums/2026/trash", params=later).raise_for_status()
            self.assertEqual(api.post("/api/trash/empty", json=selection).json(), {"removed": 1})
            self.assertEqual(api.post("/api/trash/empty", json=selection).json(), {"removed": 0})
            self.assertFalse(storage.exists())
            self.assertEqual([i["id"] for i in api.get("/api/trash").json()], [later["v"]])
            self.assertEqual(api.post(restore).status_code, 409)
        (self.source / "changed.jpg").write_bytes((self.source / "renamed.jpg").read_bytes() + b"changed")
        with self.client() as api:
            self.wait_scan(api)
            self.assertEqual([i["name"] for i in api.get("/api/inbox").json()["items"]], ["changed.jpg"])
            journal = json.loads((self.state / "trash" / (token + ".json")).read_text())
            self.assertEqual((journal["status"], journal["hash"]), ("purged", self.digest))
