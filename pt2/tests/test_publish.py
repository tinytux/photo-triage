import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from fastapi.testclient import TestClient
from app.main import create_app
from app import publish

from time import monotonic, sleep


class PublicationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source, self.archive, self.state = (root / n for n in ("source", "archive", "data"))
        self.source.mkdir()
        self.archive.mkdir()
        self.app = lambda: create_app(root, sources=[self.source], state=self.state, archive=self.archive)
        self.timestamp = 1699954321123456789
        for i in range(11):
            folder = self.source / str(i)
            folder.mkdir()
            media = folder / ("IMG_20260918.jpg" if i < 2 else f"IMG_20260918_{i}.jpg")
            media.write_bytes(f"disposable media {i}".encode())
            os.utime(media, ns=(self.timestamp, self.timestamp))

    def scan_done(self, client):
        until = monotonic() + 30
        while monotonic() < until:
            if not client.get("/api/scan").json()["running"]:
                return
            sleep(.02)
        self.fail("Scan timed out")

    def begin(self, client):
        self.scan_done(client)
        review = client.post("/api/reviews", json={"first": "2026-09-18", "last": "2026-09-18", "count": 11}).json()
        url = "/api/reviews/" + review["id"]
        for digest in review["ids"][-2:]:
            client.patch(f"{url}/items/{digest}", json={"rejected": True}).raise_for_status()
        return review, url

    def test_modified_mismatch_keeps_editable_draft_and_all_files(self):
        with TestClient(self.app()) as client:
            review, url = self.begin(client)
            preview = client.get(url + "/publication").json()
            # A destination that cannot reproduce the recorded time must fail before committing the draft.
            with patch("app.publish.os.utime"):
                result = client.post(url + "/publication", json={"token": preview["token"]})
            self.assertEqual(result.status_code, 409)
            self.assertIn("Modified", result.text)
            self.assertEqual(list(self.archive.iterdir()), [])
            self.assertEqual(list((self.state / "history").iterdir()), [])
            self.assertEqual(len(client.get("/api/inbox").json()["items"]), 11)
            self.assertEqual(client.delete(url).status_code, 204)

    def test_undated_year_assignment_survives_restart_and_late_arrival(self):
        keeper = self.source / "received.jpg"
        keeper.write_bytes(b"undated photo")
        (self.source / "discard.mp4").write_bytes(b"undated video")
        os.utime(keeper, ns=(self.timestamp, self.timestamp))
        with TestClient(self.app()) as client:
            self.scan_done(client)
            review = client.post("/api/reviews", json={"undated": True, "count": 2}).json()
            reject, keep = review["ids"]
            url = "/api/reviews/" + review["id"]
            client.patch(f"{url}/items/{reject}", json={"rejected": True}).raise_for_status()
            blocked = client.get(url + "/publication").json()
            self.assertIn(keeper.name, blocked["blocker"])
            self.assertEqual(client.post(url + "/publication", json={"token": blocked["token"]}).status_code, 409)
            item_url = f"{url}/items/{keep}"
            self.assertEqual(client.patch(item_url, json={"year": "20/2"}).status_code, 422)
            client.patch(item_url, json={"year": "2017"}).raise_for_status()
        (self.source / "late.jpg").write_bytes(b"new undated photo")
        with TestClient(self.app()) as client:
            self.scan_done(client)
            preview = client.get(url + "/publication").json()
            self.assertIsNone(preview["blocker"])
            self.assertEqual([(i["captured"], i["year"]) for i in preview["items"]], [(None, None), (None, "2017")])
            client.patch(item_url, json={"year": "2018"}).raise_for_status()
            self.assertEqual(client.post(url + "/publication", json={"token": preview["token"]}).status_code, 409)
            token = client.get(url + "/publication").json()["token"]
            client.post(url + "/publication", json={"token": token}).raise_for_status()
            target = self.archive / "2018" / keeper.name
            self.assertEqual(target.read_bytes(), keeper.read_bytes())
            self.assertEqual(target.stat().st_mtime_ns, self.timestamp)
            self.assertEqual([i["name"] for i in client.get("/api/inbox").json()["items"]
                              if i["captured"] is None], ["late.jpg"])

    def test_confirm_retry_history_xmp_and_collisions(self):
        with TestClient(self.app()) as client:
            review, url = self.begin(client)
            keeper = review["ids"][0]
            preview = client.get(url + "/publication").json()
            self.assertEqual((preview["keep"], preview["reject"]), (9, 2))
            client.patch(f"{url}/items/{keeper}", json={"rating": 5})
            self.assertEqual(client.post(url + "/publication", json={"token":preview["token"]}).status_code, 409)
            client.patch(f"{url}/items/{keeper}", json={"favorite": True})
            token = client.get(url + "/publication").json()["token"]
            (self.archive / "2026").mkdir()
            existing = self.archive / "2026" / "IMG_20260918.jpg"
            existing.write_bytes(b"existing")
            original_install = publish.install
            def fail_mid_pair(temp, target):
                if temp.name == review["ids"][1]:
                    raise OSError("interrupted after installing XMP")
                original_install(temp, target)
            with patch("app.publish.install", side_effect=fail_mid_pair):
                result = client.post(url + "/publication", json={"token": token})
            self.assertIn("interrupted", result.text)
            self.assertEqual(result.status_code, 409)
            self.assertEqual(client.delete(url).status_code, 409)
            first_history = json.loads((self.state / "history" / (keeper + ".json")).read_text())
            self.assertNotIn("created", first_history)
            first_target = self.archive / first_history["path"]
            self.assertEqual(first_target.stat().st_mtime_ns, self.timestamp)
            self.assertEqual(hashlib.sha256(first_target.read_bytes()).hexdigest(), keeper)
            xmp = ElementTree.parse(str(first_target)+".xmp").getroot()
            self.assertTrue(any(e.get("{http://ns.adobe.com/xap/1.0/}Rating")=="5" for e in xmp.iter()))
            self.assertTrue(any(e.text=="Favorite" for e in xmp.iter()))
            first_target.unlink()  # deliberate manual deletion after durable completion

        with TestClient(self.app()) as client:
            self.scan_done(client)
            result = client.post(url + "/publication", json={"token": token})
            self.assertEqual(result.status_code, 204, result.text)
            self.assertEqual(client.post(url + "/publication", json={"token": token}).status_code, 204)
            self.assertEqual(existing.read_bytes(), b"existing")
            self.assertFalse(first_target.exists())
            history = [json.loads((self.state / "history" / (i + ".json")).read_text()) for i in review["ids"]]
            self.assertEqual(sum(e["action"] == "published" for e in history), 9)
            self.assertEqual(sum(e["action"] == "rejected" for e in history), 2)
            for e in history[1:]:
                if e["action"] == "published":
                    target = self.archive / e["path"]
                    self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), e["id"])
                    self.assertEqual(target.stat().st_mtime_ns, self.timestamp)
                    self.assertTrue(Path(str(target)+".xmp").is_file())
            for i,e in enumerate(history):
                source = Path(e["sources"][0])
                if i in (0,10):
                    source.rename(self.source / f"renamed-{i}.jpg")
                elif i==1:
                    source.unlink()
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(client.get("/api/inbox").json()["items"], [])
            self.assertFalse(first_target.exists())
            self.assertTrue((self.archive / history[1]["path"]).is_file())
            self.assertEqual(list((self.state / "items").iterdir()), [])
