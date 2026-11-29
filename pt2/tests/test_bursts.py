import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import subprocess
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.bursts import find_bursts
from app.inbox import capture_order
from app.main import create_app
from app.media import original_capture


class BurstTests(unittest.TestCase):
    def test_capture_precision(self):
        self.assertEqual(original_capture("2012:07:18", None), "2012-07-18")
        self.assertEqual(original_capture("2012:07:18 16:42", None), "2012-07-18")
        self.assertEqual(original_capture("2012:07:18 16:42:00.00120+02:00", None), "2012-07-18T16:42:00.0012")
        self.assertEqual(original_capture("2012:07:18 16:42:00", "000000001"), "2012-07-18T16:42:00.000000001")

    def test_contiguous_runs_and_device_evidence(self):
        folders = [(Path("/in/b"), "B"), (Path("/in"), "A")]
        def photo(n, second, **changes):
            return {"id": str(n), "name": str(n), "version": 2, "sources": ["/in/photo.jpg"], "kind": "photo",
                    "camera_serial": None, "captured": "2026-01-01T12:00:" + second,
                    "date_source": "DateTimeOriginal", **changes}
        def groups(rows):
            return [b["ids"] for b in find_bursts(sorted(rows, key=capture_order), folders)]

        rows = [photo(i, f"{2*i:02d}") for i in range(9)]
        self.assertEqual(groups(rows), [["0", "1", "2", "3", "4", "5"], ["6", "7", "8"]])
        self.assertEqual(groups([photo(2, "01"), photo(1, "01"), photo(3, "03")]), [["1", "2", "3"]])
        self.assertEqual(groups([photo(0, "00"), photo(1, "02.000000001"), photo(2, "03")]), [])
        for change in ({"sources": ["/in/b/x.jpg"]}, {"sources": ["/in/b/x.jpg", "/in/x.jpg"]},
                       {"sources": ["/other/x.jpg"]}, {"camera_serial": "other"},
                       {"date_source": "filename"}, {"kind": "video"}, {"version": 1}):
            self.assertEqual(groups([photo(0, "00"), photo(1, "01", **change), photo(2, "02")]), [], change)
        self.assertEqual(groups([photo(1, "00", captured="2026-01-01T23:59:59"),
                                 photo(2, "00", captured="2026-01-02T00:00:00"),
                                 photo(3, "00", captured="2026-01-02T00:00:01")]), [])
        self.assertEqual(groups([photo(i, "00", sources=["/other/x.jpg"], camera_serial="123")
                                 for i in range(3)]), [["0", "1", "2"]])
        self.assertEqual(groups([photo(i, "00", captured="2026-01-01") for i in range(3)]), [])

    def test_migration_stale_membership_and_frozen_publication(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        source, state, archive = (root / n for n in ("phone", "state", "years"))
        source.mkdir()
        archive.mkdir()
        self.enterContext(patch.dict(os.environ, PT2_DEVICE_FOLDERS=json.dumps({str(source): "Phone A"})))
        def client():
            return TestClient(create_app(root, sources=[source], state=state, archive=archive))
        def wait(api):
            deadline = monotonic() + 30
            while api.get("/api/scan").json()["running"]:
                self.assertLess(monotonic(), deadline)
                sleep(.02)
        def add(name, fraction):
            path = source / name
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=orange:s=32x32",
                            "-frames:v", "1", "-threads", "1", str(path)], check=True)
            subprocess.run(["exiftool", "-overwrite_original", "-DateTimeOriginal=2010:02:03 10:00:00",
                            "-SubSecTimeOriginal=" + fraction, str(path)], check=True, capture_output=True)

        for name, fraction in [("c.jpg", "003"), ("a.jpg", "02"), ("b.jpg", "4")]:
            add(name, fraction)
        with client() as api:
            wait(api)
            inbox = api.get("/api/inbox").json()
            ids = inbox["bursts"][0]["ids"]
            self.assertEqual([r["name"] for r in inbox["items"]], ["c.jpg", "a.jpg", "b.jpg"])
            self.assertTrue(inbox["items"][0]["captured"].endswith(".003"))
        journal = state / "items" / ids[0] / "item.json"
        record = json.loads(journal.read_text())
        record.update(version=1, captured=record["captured"][:19])
        record.pop("camera_serial")
        journal.write_text(json.dumps(record))
        (source / "c.jpg").unlink()
        add("new.jpg", "5")
        with client() as api:
            wait(api)
            self.assertEqual(json.loads(journal.read_text())["captured"], "2010-02-03T10:00:00.003")
            self.assertEqual(api.post("/api/reviews", json={"ids": ids, "reference": ids[1]}).status_code, 409)
            [burst] = api.get("/api/inbox").json()["bursts"]
            request = {"ids": burst["ids"], "reference": burst["ids"][-1]}
            review = api.post("/api/reviews", json=request).json()
            self.assertEqual(review["selected"], burst["ids"][-2])
            self.assertEqual(api.post("/api/reviews", json=request).json(), review)
            url = "/api/reviews/" + review["id"]
            api.put(url + "/view/inbox").raise_for_status()
        add("late.jpg", "6")
        with client() as api:
            wait(api)
            self.assertEqual(api.put(url + "/view/review").json()["ids"], burst["ids"])
            api.patch(url + "/items/" + review["selected"], json={"rejected": True}).raise_for_status()
            pub = url + "/publication"
            token = api.get(pub).json()["token"]
            api.post(pub, json={"token": token}).raise_for_status()
            self.assertEqual([r["name"] for r in api.get("/api/inbox").json()["items"]], ["late.jpg"])
            self.assertEqual(len(list((archive / "2010").glob("*.jpg"))), 3)
