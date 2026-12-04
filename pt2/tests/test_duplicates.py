import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from fastapi.testclient import TestClient

from app.duplicates import find_duplicate_groups, hamming
from app.main import create_app
from app.media import PHASH_ALGO, perceptual_hash


def make_jpg(path: Path, source="testsrc=size=96x64:rate=25"):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
                    "-frames:v", "1", "-threads", "1", str(path)], check=True)


def resize(src: Path, dst: Path, factor="iw/2:ih/2"):
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"scale={factor}", "-q:v", "5",
                    "-threads", "1", str(dst)], check=True)


class PhashTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_signal_separates_duplicates_from_unrelated(self):
        original = self.root / "original.jpg"
        make_jpg(original)
        ph = perceptual_hash(original)
        self.assertRegex(ph, r"^[0-9a-f]{16}$")
        self.assertEqual(hamming(int(ph, 16), int(perceptual_hash(original), 16)), 0)
        copy = self.root / "copy.jpg"
        resize(original, copy)
        self.assertLessEqual(hamming(int(ph, 16), int(perceptual_hash(copy), 16)), 10)
        tiny = self.root / "tiny.jpg"
        resize(original, tiny, "iw/4:ih/4")
        self.assertLessEqual(hamming(int(ph, 16), int(perceptual_hash(tiny), 16)), 10)
        unrelated = self.root / "unrelated.jpg"
        make_jpg(unrelated, "gradients=size=96x64:rate=25")
        other = perceptual_hash(unrelated)
        self.assertGreater(hamming(int(ph, 16), int(other, 16)), 10)
        # a text file masquerading as .jpg yields no fingerprint
        fake = self.root / "fake.jpg"
        fake.write_bytes(b"not an image")
        self.assertIsNone(perceptual_hash(fake))

    def test_grouping_and_reference_rules(self):
        def row(i, ph, w=100, h=100, captured=None):
            return {"id": f"{i:064x}", "name": f"{i}.jpg", "kind": "photo",
                    "captured": captured or f"2026-01-01T10:00:0{i}",
                    "size": 1000, "version": 3, "phash_algo": PHASH_ALGO, "phash": ph,
                    "width": w, "height": h, "date_source": "DateTimeOriginal", "sources": []}
        a = row(1, "00" * 8)          # phash 0
        b = row(2, "00" * 7 + "01")    # distance 1 from a
        big = row(3, "00" * 7 + "03", w=4000, h=3000)  # distance 2 from a, largest
        other = row(4, "ff" * 8)       # far away
        rows = [a, b, big, other]
        published = (int("00" * 7 + "02", 16), {"id": "p" * 64, "action": "published",
                                                 "path": "2022/keeper.jpg", "name": "keeper.jpg", "phash": "00" * 7 + "02"})
        rejected = (int("00" * 7 + "04", 16), {"id": "r" * 64, "action": "rejected", "name": "old.jpg",
                                                "phash": "00" * 7 + "04"})
        groups = find_duplicate_groups(rows, [published, rejected], 10)
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertEqual(g["reference"]["kind"], "published")
        self.assertEqual(g["reference"]["year"], "2022")
        self.assertEqual(g["reference"]["name"], "keeper.jpg")
        self.assertEqual({c["id"] for c in g["duplicates"]}, {a["id"], b["id"], big["id"]})
        self.assertEqual(sorted(c["dist"] for c in g["duplicates"]), [1, 1, 2])  # distances to the published receipt
        # without the published receipt, the largest pending copy is the reference
        groups = find_duplicate_groups(rows, [rejected], 10)
        self.assertEqual(groups[0]["reference"]["kind"], "pending")
        self.assertEqual(groups[0]["reference"]["hash"], big["id"])
        # a lone unmatched pending photo forms no group
        self.assertEqual(find_duplicate_groups([other], [], 10), [])


class DuplicateFlowTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.source, self.archive, self.state = (root / n for n in ("source", "archive", "data"))
        self.source.mkdir()
        self.archive.mkdir()
        self.app = lambda: create_app(root, sources=[self.source], state=self.state, archive=self.archive)
        self.original = self.source / "IMG_20260918_101010.jpg"
        make_jpg(self.original)
        subprocess.run(["exiftool", "-overwrite_original", "-DateTimeOriginal=2026:09:18 10:10:10",
                        str(self.original)], check=True, capture_output=True)
        self.digest = hashlib.sha256(self.original.read_bytes()).hexdigest()

    def scan_done(self, client):
        until = monotonic() + 30
        while monotonic() < until:
            if not client.get("/api/scan").json()["running"]:
                return
            sleep(.02)
        self.fail("Scan timed out")

    def publish_all(self, client):
        self.scan_done(client)
        review = client.post("/api/reviews", json={"first": "2026-09-18", "last": "2026-09-18", "count": 1}).json()
        url = "/api/reviews/" + review["id"]
        token = client.get(url + "/publication").json()["token"]
        client.post(url + "/publication", json={"token": token}).raise_for_status()

    def test_duplicate_of_published_and_of_rejected_detected(self):
        with TestClient(self.app()) as client:
            self.publish_all(client)
            receipt = json.loads((self.state / "history" / (self.digest + ".json")).read_text())
            self.assertEqual(receipt["action"], "published")
            self.assertIn("phash", receipt)
            self.assertEqual(receipt.get("phash_algo"), PHASH_ALGO)
            self.assertEqual(client.get("/api/duplicates").json()["groups"], [])

            copy = self.source / "IMG-20260918-WA0001.jpg"
            resize(self.original, copy)
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(len(client.get("/api/inbox").json()["items"]), 1)
            groups = client.get("/api/duplicates").json()["groups"]
            self.assertEqual(len(groups), 1)
            group = groups[0]
            self.assertEqual(group["reference"]["kind"], "published")
            self.assertEqual(group["reference"]["hash"], self.digest)
            self.assertEqual(group["reference"]["year"], "2026")
            self.assertEqual(len(group["duplicates"]), 1)
            copy_id = group["duplicates"][0]["id"]

            # start a fixed duplicate review and reject the duplicate through it
            review = client.post("/api/reviews", json={"duplicate_group": {"ids": [copy_id],
                "reference": {"kind": "published", "hash": self.digest}}}).json()
            self.assertTrue(review["duplicate"])
            url = "/api/reviews/" + review["id"]
            self.assertEqual(client.post("/api/reviews", json={"duplicate_group": {"ids": [copy_id],
                "reference": {"kind": "published", "hash": self.digest}}}).json(), review)
            # a published reference is not staged, so the review media route refuses it
            self.assertEqual(client.get(f"{url}/items/{self.digest}/media").status_code, 409)
            client.patch(f"{url}/items/{copy_id}", json={"rejected": True}).raise_for_status()
            token = client.get(url + "/publication").json()["token"]
            client.post(url + "/publication", json={"token": token}).raise_for_status()
            copy_receipt = json.loads((self.state / "history" / (copy_id + ".json")).read_text())
            self.assertEqual(copy_receipt["action"], "rejected")
            self.assertIn("phash", copy_receipt)
            self.assertEqual(client.get("/api/inbox").json()["items"], [])
            self.assertEqual(client.get("/api/duplicates").json()["groups"], [])

            # identical bytes under a new name never return
            copy.rename(self.source / "renamed-copy.jpg")
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(client.get("/api/inbox").json()["items"], [])

            # a fresh resized variant still matches both the keeper and the rejected copy
            variant = self.source / "IMG-20261001-WA0009.jpg"
            resize(self.original, variant, "iw/4:ih/4")
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(len(client.get("/api/inbox").json()["items"]), 1)
            groups = client.get("/api/duplicates").json()["groups"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["reference"]["kind"], "published")  # published keeper still wins

    def test_pending_only_group_and_group_change_conflict(self):
        with TestClient(self.app()) as client:
            self.scan_done(client)
            wa = self.source / "IMG-20260918-WA0002.jpg"
            resize(self.original, wa)
            threema = self.source / "image-20260918-101010 (1).jpeg"
            resize(self.original, threema, "iw/3:ih/3")
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(len(client.get("/api/inbox").json()["items"]), 3)
            groups = client.get("/api/duplicates").json()["groups"]
            self.assertEqual(len(groups), 1)
            group = groups[0]
            self.assertEqual(group["reference"]["kind"], "pending")
            self.assertEqual(group["reference"]["hash"], self.digest)  # largest resolution
            self.assertEqual(len(group["duplicates"]), 3)  # original plus both resized copies
            ids = [c["id"] for c in group["duplicates"]]
            review = client.post("/api/reviews", json={"duplicate_group": {"ids": ids,
                "reference": {"kind": "pending", "hash": self.digest}}}).json()
            # the pending reference is servable through the review media route
            self.assertEqual(client.get(f"/api/reviews/{review['id']}/items/{self.digest}/media").content[:2], b"\xff\xd8")
            # a new similar arrival (different bytes, still within threshold) changes the group
            late = self.source / "IMG-20261002-WA0003.jpg"
            resize(self.original, late, "iw/4:ih/4")
            client.post("/api/scan")
            self.scan_done(client)
            self.assertEqual(client.delete("/api/reviews/" + review["id"]).status_code, 204)
            result = client.post("/api/reviews", json={"duplicate_group": {"ids": ids,
                "reference": {"kind": "pending", "hash": self.digest}}})
            self.assertEqual(result.status_code, 409)

    def test_version2_record_enriched_on_restart(self):
        with TestClient(self.app()) as client:
            self.scan_done(client)
            self.assertEqual(len(client.get("/api/inbox").json()["items"]), 1)
        item = self.state / "items" / self.digest / "item.json"
        record = json.loads(item.read_text())
        legacy = {k: v for k, v in record.items() if k not in ("phash", "phash_algo", "width", "height")}
        legacy["version"] = 2
        item.write_text(json.dumps(legacy))
        with TestClient(self.app()) as client:
            self.scan_done(client)
            self.assertEqual(client.get("/api/duplicates").json()["groups"], [])  # single item, no match
            record = json.loads(item.read_text())
            self.assertEqual(record["version"], 3)
            self.assertEqual(record["phash_algo"], PHASH_ALGO)
            self.assertRegex(record["phash"], r"^[0-9a-f]{16}$")
            self.assertEqual(record["width"], 96)
            # the enriched fingerprint still groups: add a resized copy
            copy = self.source / "copy.jpg"
            resize(self.original, copy)
            client.post("/api/scan")
            self.scan_done(client)
            groups = client.get("/api/duplicates").json()["groups"]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0]["reference"]["kind"], "pending")
            self.assertEqual(groups[0]["reference"]["hash"], self.digest)
