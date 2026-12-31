import json
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from app.main import create_app


class InboxTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.sources = [root / "phone", root / "received"]
        for folder in self.sources:
            folder.mkdir()
        self.camera = self.sources[0] / "DCIM" / "Camera"
        self.camera.mkdir(parents=True)
        self.state = root / "data"
        frontend = root / "dist"
        frontend.mkdir()
        self.app = lambda: create_app(frontend, state=self.state, sources=self.sources)

    def wait(self, client):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = client.get("/api/scan").json()
            if not status["running"]:
                return status
            time.sleep(.02)
        self.fail("scan did not finish")

    def sample(self, name, color, folder=None):
        path = (folder or self.camera) / name
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={color}:s=64x48:r=25", "-frames:v", "1",
                        "-threads", "1", str(path)], check=True)
        return path

    def test_mixed_scan_restart_and_late_arrival(self):
        photo = self.sample("camera.jpg", "red")
        subprocess.run(["exiftool", "-overwrite_original", "-DateTimeOriginal=2026:10:03 11:22:33",
                        str(photo)], check=True, capture_output=True)
        movie = self.sample("VID_20261004_155811.mp4", "green")
        self.sample("clip.mpeg", "blue", self.sources[1])
        modified = photo.stat().st_mtime_ns
        with TestClient(self.app()) as client:
            status = self.wait(client)
            self.assertEqual((status["added"], status["issues"]), (3, 0), status)
            rows = client.get("/api/inbox").json()["items"]
            self.assertEqual([r["captured"] for r in rows],
                             ["2026-10-03T11:22:33", "2026-10-04T15:58:11", None])
            for row in rows:
                self.assertTrue(row["preview"], row)
                preview = client.get(f"/api/inbox/{row['id']}/preview")
                self.assertEqual(preview.content[:2], b"\xff\xd8")
            selected = rows[1]["id"]
            self.assertEqual(client.put(f"/api/inbox/{selected}/selection").status_code, 204)
            staged = self.state / "items" / rows[0]["id"]
            metadata = json.loads((staged / "item.json").read_text())
            self.assertEqual(metadata["modified_ns"], modified)
            self.assertEqual(photo.read_bytes(), (staged / "original.jpg").read_bytes())
            self.assertEqual(photo.stat().st_mtime_ns, modified)

        self.sample("IMG_20260918_121314.jpg", "yellow")
        shutil.copyfile(movie, self.sources[1] / "another-name.mp4")
        (self.camera / "link.jpg").symlink_to(photo)
        # Simulate a kill before staging was committed.
        partial = self.state / ".pt2-staging" / "item-interrupted"
        partial.mkdir()
        (partial / "original.mp4").write_bytes(b"incomplete")
        with TestClient(self.app()) as client:
            self.assertEqual(self.wait(client)["added"], 1)
            inbox = client.get("/api/inbox").json()
            self.assertEqual(inbox["selected"], selected)
            self.assertEqual(len(inbox["items"]), 4)
            self.assertEqual(inbox["items"][0]["captured"], "2026-09-18T12:13:14")
            self.assertEqual(list((self.state / ".pt2-staging").iterdir()), [])
            client.post("/api/scan")
            self.assertEqual(self.wait(client)["added"], 0)

        self.sources[0].rename(self.sources[0].with_name("disconnected"))
        with TestClient(self.app()) as client:
            self.assertGreater(self.wait(client)["issues"], 0)
            self.assertEqual(client.get("/api/inbox").json(), inbox)
            self.assertEqual(client.get(f"/api/inbox/{selected}/preview").status_code, 200)

    def test_fixed_review_survives_restart_and_late_arrival(self):
        self.sample("IMG_20261003_090000.jpg", "red")
        self.sample("VID_20261003_100000.mp4", "blue")
        self.sample("received.jpg", "green")
        selection = {"first": "2026-10-03", "last": "2026-10-03", "count": 2}
        with TestClient(self.app()) as client:
            self.wait(client)
            self.assertEqual(client.post("/api/reviews", json={**selection, "count": 1}).status_code, 409)
            review = client.post("/api/reviews", json=selection).json()
            url = "/api/reviews/" + review["id"]
            first, second = review["ids"]
            self.assertEqual(review["selected"], first)
            self.assertEqual(client.post("/api/reviews", json=selection).json(), review)
            self.assertEqual(client.put(url + "/selection/" + second).status_code, 200)
            self.assertEqual(client.put(url + "/selection/" + "f" * 64).status_code, 409)

        self.sample("IMG_20261003_093000.jpg", "yellow")
        with TestClient(self.app()) as client:
            self.assertEqual(self.wait(client)["added"], 1)
            snapshot = client.get("/api/inbox").json()
            self.assertEqual(len(snapshot["items"]), 4)
            self.assertEqual(snapshot["review"], {**review, "selected": second})
            self.assertEqual(client.put(url + "/view/inbox").json()["view"], "inbox")
            self.assertEqual(client.put("/api/inbox/" + first + "/selection").status_code, 204)
        with TestClient(self.app()) as client:
            self.wait(client)
            self.assertEqual(client.get("/api/inbox").json()["review"]["view"], "inbox")
            resumed = client.put(url + "/view/review").json()
            self.assertEqual(resumed, {**review, "selected": second})
            self.assertEqual(client.delete(url).status_code, 204)
            self.assertEqual(client.delete(url).status_code, 204)
            snapshot = client.get("/api/inbox").json()
            self.assertIsNone(snapshot["review"])
            self.assertEqual(snapshot["selected"], first)
            self.assertEqual(len(snapshot["items"]), 4)
            next_review = client.post("/api/reviews", json={**selection, "count": 3}).json()
            self.assertNotEqual(next_review["id"], review["id"])
            self.assertEqual(client.delete(url).status_code, 409)
            self.assertEqual(client.get("/api/inbox").json()["review"], next_review)

    def test_comparison_pin_is_durable_and_protected_from_stale_edits(self):
        for name in ("01.jpg", "02.mp4", "03.jpg", "04.jpg"):
            (self.camera / name).write_bytes(name.encode())
        with TestClient(self.app()) as client:
            self.wait(client)
            review = client.post("/api/reviews", json={"undated": True, "count": 4}).json()
            first, video, middle, last = review["ids"]
            url = "/api/reviews/" + review["id"]
            client.put(url + "/selection/" + middle).raise_for_status()
            pin = url + "/reference/" + middle
            pair = client.put(pin).json()
            self.assertEqual((pair["reference"], pair["selected"]), (middle, last))
            self.assertEqual(client.put(pin).json(), pair)
            for invalid in (middle, video):
                self.assertEqual(client.put(url + "/selection/" + invalid).status_code, 409)
                self.assertEqual(client.patch(url + "/items/" + invalid, json={"rejected": True}).status_code, 409)
            client.put(url + "/selection/" + first).raise_for_status()
        with TestClient(self.app()) as client:
            self.wait(client)
            restored = client.get("/api/inbox").json()["review"]
            self.assertEqual((restored["reference"], restored["selected"]), (middle, first))
            result = client.patch(url + "/items/" + first + "?advance_on_reject=true", json={"rejected": True}).json()
            self.assertEqual((result["reference"], result["selected"]), (middle, last))
            cleared = client.delete(url + "/reference").json()
            self.assertEqual(cleared["decisions"], {first: {"rejected": True}})
            self.assertEqual(cleared["selected"], last)
            client.put(url + "/selection/" + video).raise_for_status()
            self.assertEqual(client.put(url + "/reference/" + video).status_code, 409)

    def test_review_draft_migration_media_and_abort(self):
        original = self.sample("IMG_20261003_090000.jpg", "red")
        self.sample("VID_20261003_100000.mpeg", "blue")
        for i in range(9):
            (self.camera / f"IMG_20261003_17{i:04}.jpg").write_bytes(original.read_bytes() + bytes([i]))
        selection = {"first": "2026-10-03", "last": "2026-10-03", "count": 11}
        with TestClient(self.app()) as client:
            self.wait(client)
            review = client.post("/api/reviews", json=selection).json()
        photo, movie = review["ids"][:2]
        # Simulate a session from the earlier build, and pre-review item metadata.
        review.pop("decisions")
        (self.state / "review.json").write_text(json.dumps(review))
        metadata = self.state / "items" / photo / "item.json"
        base = {**json.loads(metadata.read_text()), "rating": 4, "favorite": True}
        metadata.write_text(json.dumps(base))
        url = "/api/reviews/" + review["id"]
        item = url + "/items/" + photo
        video = url + "/items/" + movie
        with TestClient(self.app()) as client:
            self.wait(client)
            self.assertEqual(client.get("/api/inbox").json()["review"]["decisions"], {})
            self.assertEqual(client.get(item + "/media").content[:2], b"\xff\xd8")
            partial = client.get(video + "/media", headers={"Range": "bytes=0-15"})
            self.assertEqual((partial.status_code, len(partial.content)), (206, 16))
            compatible = client.get(video + "/media?compatible=true")
            self.assertEqual(compatible.headers["content-type"], "video/webm", compatible.text[:80] if not compatible.is_success else "")
            self.assertEqual(compatible.content[:4], bytes.fromhex("1a45dfa3"))
            for change in [{"rating": 7}, {"rating": True}, {"favorite": None}, {"unknown": False}]:
                self.assertEqual(client.patch(item, json=change).status_code, 422)
            self.assertEqual(client.patch(url + "/items/" + "a"*64, json={"rating": 1}).status_code, 409)
            for change in [{"rating": 0}, {"favorite": False}, {"rejected": True}]:
                self.assertEqual(client.patch(item, json=change).status_code, 200)
            client.patch(video, json={"favorite": True})
            client.patch(video, json={"rejected": True})
            client.put(url + "/selection/" + movie)
            client.put(url + "/view/inbox")
            self.assertEqual(client.patch(item, json={"rating": 1}).status_code, 409)

        with TestClient(self.app()) as client:
            self.wait(client)
            resumed = client.put(url + "/view/review").json()
            self.assertEqual(resumed["selected"], movie)
            self.assertEqual(resumed["decisions"], {
                photo: {"rating": 0, "favorite": False, "rejected": True},
                movie: {"favorite": True, "rejected": True}})
            self.assertEqual(client.patch(item, json={"rejected": False}).json()["decisions"][photo],
                             {"rating": 0, "favorite": False})
            self.assertEqual(client.delete(url).status_code, 204)
            self.assertEqual(client.patch(item, json={"rating": 2}).status_code, 409)
            snapshot = client.get("/api/inbox").json()
            self.assertIsNone(snapshot["review"])
            self.assertEqual(len(snapshot["items"]), 11)
            self.assertEqual(json.loads(metadata.read_text()), base)
            self.assertEqual((self.state / "items" / photo / "original.jpg").read_bytes(), original.read_bytes())
            self.assertTrue((self.state / "items" / movie / "original.mpeg").is_file())
            self.assertEqual(client.post("/api/reviews", json=selection).json()["decisions"], {})

    def test_legacy_token_publication_job_is_discarded_on_load(self):
        self.sample("IMG_20261003_090000.jpg", "red")
        with TestClient(self.app()) as client:
            self.wait(client)
            review = client.post("/api/reviews", json={"first": "2026-10-03", "last": "2026-10-03", "count": 1}).json()
        url = "/api/reviews/" + review["id"]
        # Simulate a review journal from the token-confirmed build.
        review["publication"] = {"summary": {"keep": 1, "reject": 0, "token": "ab" * 32},
                                 "entries": [], "scratch": ".pt2-publish-legacy", "owner": "legacy"}
        (self.state / "review.json").write_text(json.dumps(review))
        with TestClient(self.app()) as client:
            self.wait(client)
            snapshot = client.get("/api/inbox").json()
            self.assertIsNone(snapshot["review"])
            self.assertEqual(len(snapshot["items"]), 1)
            self.assertEqual(json.loads((self.state / "review.json").read_text()), None)
            self.assertEqual(client.patch(f"{url}/items/{review['ids'][0]}", json={"rating": 2}).status_code, 409)

    def test_placeholder_and_configured_empty_input(self):
        for root in self.sources:
            (root / ".pt2-placeholder").touch()
        with TestClient(self.app()) as client:
            self.assertEqual(self.wait(client)["inputs"], [])
            (self.sources[1] / ".pt2-placeholder").unlink()
            client.post("/api/scan")
            self.assertEqual(self.wait(client)["inputs"], [str(self.sources[1])])

    def test_simultaneous_writers_and_selection_validation(self):
        with TestClient(self.app()) as client:
            with self.assertRaises(BlockingIOError):
                with TestClient(self.app()):
                    pass
            self.assertEqual(client.put("/api/inbox/" + "a"*64 + "/selection").status_code, 404)
            self.assertEqual(client.get("/api/inbox/bad/preview").status_code, 422)
