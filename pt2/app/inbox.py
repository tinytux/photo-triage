"""Single-writer, file-backed staging for the local inbox."""
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

from .bursts import find_bursts
from .duplicates import find_duplicate_groups
from .media import PHOTOS, VIDEOS, PHASH_ALGO, capture_metadata, make_preview, perceptual_hash
from .trash import ArchiveTrash
from . import publish
from .publish import atomic_json as write_json, sync_dir as sync_directory


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def capture_order(record):
    return record["captured"] is None, record["captured"] or "", record["name"], record["id"]


class ReviewConflict(Exception):
    pass


class Inbox:
    def __init__(self, state: Path, sources: list[Path], archive: Path | None = None, device_folders=None,
                 max_hamming: int = 10):
        self.state = state.resolve()
        self.sources = sources
        self.device_folders = sorted((device_folders or {}).items(), key=lambda entry: len(entry[0].parts), reverse=True)
        self.archive = archive.resolve() if archive else None
        self.max_hamming = max_hamming
        self.history_dir = self.state / "history"
        self.trash = ArchiveTrash(self.state)
        self.finalized = set()
        self.phash_index = []
        self.items = self.state / "items"
        self.staging = self.state / ".pt2-staging"
        self.mutex = Lock()
        self.stop = Event()
        self.worker = None
        self.writer = None
        self.records = {}
        self.selected = None
        self.review = None
        self.status = {}

    def open(self):
        for root in self.sources:
            if root.resolve().is_relative_to(self.state) or self.state.is_relative_to(root.resolve()):
                raise ValueError("Keep the inbox state directory separate from its inputs")
        self.state.mkdir(exist_ok=True, parents=True)
        self.writer = (self.state / "writer.lock").open("a")
        try:
            fcntl.flock(self.writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.history_dir.mkdir(exist_ok=True)
            self.finalized = {p.stem for p in self.history_dir.glob("*.json") if len(p.stem) == 64}
            self.phash_index = []
            for receipt in self.history_dir.glob("*.json"):
                if len(receipt.stem) != 64:
                    continue
                try:
                    entry = json.loads(receipt.read_text())
                except (OSError, ValueError):
                    continue
                if entry.get("phash_algo") == PHASH_ALGO and entry.get("phash"):
                    self.phash_index.append((int(entry["phash"], 16), entry))
            self.trash.open()
            self.finalized.update(r["hash"] for r in self.trash.entries.values())
            self.items.mkdir(exist_ok=True)
            self.staging.mkdir(exist_ok=True)
            for partial in self.staging.glob("item-*"):
                if partial.is_dir() and not partial.is_symlink():
                    shutil.rmtree(partial)
            sync_directory(self.state)
            for digest in {r["hash"] for r in self.trash.entries.values()}:
                if (self.items / digest).is_dir():
                    shutil.rmtree(self.items / digest)
            for path in self.items.glob("*/item.json"):
                record = json.loads(path.read_text())
                if record["id"] not in self.finalized:
                    self.records[record["id"]] = record
            selection = self.state / "selection.json"
            if selection.exists():
                self.selected = json.loads(selection.read_text())["id"]
                if self.selected in self.finalized:
                    write_json(selection, {"id": None})
                    self.selected = None
            review_file = self.state / "review.json"
            if review_file.exists():
                self.review = json.loads(review_file.read_text())
                if self.review is not None:
                    self.review.setdefault("decisions", {})
            self.start_scan()
        except BaseException:
            self.writer.close()
            raise

    def close(self):
        self.stop.set()
        self.worker.join()
        self.writer.close()

    def start_scan(self):
        with self.mutex:
            if self.worker and self.worker.is_alive():
                return
            self.status = {"running": True, "added": 0, "checked": 0, "issues": 0, "messages": [],
                           "inputs": []}
            self.worker = Thread(target=self.scan, name="inbox-scan")
            self.worker.start()

    def report(self, exc):
        with self.mutex:
            self.status["issues"] += 1
            if len(self.status["messages"]) < 12:
                self.status["messages"].append(str(exc))

    def scan(self):
        try:
            self.enrich_staged_photos()
            for root in self.sources:
                if (root / ".pt2-placeholder").is_file():
                    continue
                with self.mutex:
                    self.status["inputs"].append(str(root))
                for directory, folders, files in os.walk(root, onerror=self.report):
                    # Separate bind mounts can expose the same host directory under different paths.
                    if self.stop.is_set():
                        return
                    if os.path.samefile(directory, self.state):
                        folders.clear()
                        self.report(f"Skipping inbox state inside input: {directory}")
                        continue
                    folders.sort()
                    for name in sorted(files):
                        if self.stop.is_set():
                            return
                        path = Path(directory) / name
                        if path.suffix.lower() not in PHOTOS | VIDEOS or path.is_symlink():
                            continue
                        try:
                            added = self.stage(path)
                            with self.mutex:
                                self.status["checked"] += 1
                                self.status["added"] += added
                        except (OSError, ValueError, subprocess.SubprocessError) as exc:
                            self.report(f"{path}: {exc}")
        except Exception as exc:
            self.report(exc)
        finally:
            with self.mutex:
                self.status["running"] = False

    def enrich_staged_photos(self):
        with self.mutex:
            legacy = [r for r in self.records.values() if r["kind"] == "photo" and r["version"] < 3]
        for record in legacy:
            if self.stop.is_set():
                return
            directory = self.items / record["id"]
            original = directory / ("original" + Path(record["name"]).suffix.lower())
            try:
                stamp, tag, serial, width, height = capture_metadata(original, record["name"])
                phash = perceptual_hash(original)
                with self.mutex:
                    current = self.records.get(record["id"])
                    if not current:
                        continue
                    if current["version"] == 1:
                        if not (tag == current["date_source"] == "DateTimeOriginal"
                                and (stamp or "")[:19] == (current["captured"] or "")[:19]):
                            continue  # Keep the established date. Retry unavailable metadata on the next scan.
                        current = {**current, "version": 2, "captured": stamp, "camera_serial": serial}
                    updated = {**current, "version": 3, "width": width, "height": height}
                    if phash:
                        updated["phash_algo"] = PHASH_ALGO
                        updated["phash"] = phash
                    write_json(directory / "item.json", updated)
                    self.records[record["id"]] = updated
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self.report(exc)

    def stage(self, path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("expected a regular file")
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            if fingerprint(before) != fingerprint(path.lstat()):
                raise ValueError("changed during scan")
            with self.mutex:
                if digest in self.finalized:
                    return False
                known = self.records.get(digest)
                if known:
                    if str(path) not in known["sources"]:
                        record = {**known, "sources": [*known["sources"], str(path)]}
                        write_json(self.items / digest / "item.json", record)
                        self.records[digest] = record
                    return False
            record = self.stage_new(path, source, before, digest)
        with self.mutex:
            # Trash can finalize a legacy asset while this thread stages a duplicate.
            if digest in self.finalized:
                shutil.rmtree(self.items / digest)
                sync_directory(self.items)
                return False
            self.records[digest] = record
        return True

    def stage_new(self, path, source, before, digest):
        with tempfile.TemporaryDirectory(prefix="item-", dir=self.staging) as scratch:
            pending = Path(scratch)
            original = pending / ("original" + path.suffix.lower())
            source.seek(0)
            with original.open("w+b") as copy:
                shutil.copyfileobj(source, copy, length=1024 * 1024)
                copy.flush()
                os.fsync(copy.fileno())
                copy.seek(0)
                if hashlib.file_digest(copy, "sha256").hexdigest() != digest:
                    raise ValueError("copy verification failed")
            if fingerprint(before) != fingerprint(path.lstat()):
                raise ValueError("changed during staging")
            captured, date_source, serial, width, height = capture_metadata(original, path.name)
            kind = "video" if path.suffix.lower() in VIDEOS else "photo"
            phash = perceptual_hash(original) if kind == "photo" else None
            record = {
                "version": 3, "id": digest, "name": path.name, "sources": [str(path)],
                "kind": kind, "size": before.st_size, "modified_ns": before.st_mtime_ns,
                "captured": captured, "date_source": date_source, "camera_serial": serial,
                "width": width, "height": height,
                "preview": make_preview(original, pending / "preview.jpg"),
            }
            if phash:
                record["phash_algo"] = PHASH_ALGO
                record["phash"] = phash
            write_json(pending / "item.json", record)
            os.rename(pending, self.items / digest)
            sync_directory(self.items)
        return record

    def scan_status(self):
        with self.mutex:
            return {**self.status, "messages": self.status["messages"].copy(),
                    "inputs": self.status["inputs"].copy()}

    def snapshot(self):
        with self.mutex:
            rows = list(self.records.values())
            selected = self.selected
            review = self.review
        rows.sort(key=capture_order)
        fields = ("id", "name", "kind", "captured", "preview")
        items = [{**{k: r[k] for k in fields}, "rating": r.get("rating", 0),
                  "favorite": r.get("favorite", False)} for r in rows]
        return {"items": items, "selected": selected, "review": review,
                "bursts": find_bursts(rows, self.device_folders)}

    def select(self, digest):
        with self.mutex:
            if digest not in self.records:
                raise KeyError(digest)
            write_json(self.state / "selection.json", {"id": digest})
            self.selected = digest

    def _save_review(self, review):
        # Called under mutex. Replace the in-memory snapshot only after the durable write.
        write_json(self.state / "review.json", review)
        self.review = review
        return review

    def start_review(self, first, last, count):
        with self.mutex:
            if self.review:
                if not (self.review.get("burst") or self.review.get("duplicate")) and (first, last, count) == (
                        self.review["first"], self.review["last"], len(self.review["ids"])):
                    return self.review
                raise ReviewConflict("An existing review can be resumed from the inbox.")
            if first is None:
                candidates = (r for r in self.records.values() if r["captured"] is None)
            else:
                candidates = (r for r in self.records.values() if r["captured"] and first <= r["captured"][:10] <= last)
            rows = sorted(candidates, key=capture_order)
            if len(rows) != count:
                raise ReviewConflict("The inbox changed. Check the new item count and start again.")
            ids = [r["id"] for r in rows]
            return self._save_review({"id": uuid4().hex, "first": first, "last": last,
                                      "ids": ids, "selected": ids[0], "view": "review", "decisions": {}})

    def start_burst(self, ids, reference):
        with self.mutex:
            if self.review:
                if self.review.get("burst") and self.review["ids"] == ids:
                    return self.review
                raise ReviewConflict("Resume the existing review before starting another.")
            rows = sorted(self.records.values(), key=capture_order)
            if reference not in ids or not any(b["ids"] == ids for b in find_bursts(rows, self.device_folders)):
                raise ReviewConflict("The burst changed. Check the updated strip and compare again.")
            day = self.records[reference]["captured"][:10]
            index = ids.index(reference)
            candidate = ids[index + 1] if index + 1 < len(ids) else ids[index - 1]
            return self._save_review({"id": uuid4().hex, "first": day, "last": day, "burst": True,
                                      "ids": ids, "reference": reference, "selected": candidate,
                                      "view": "review", "decisions": {}})

    def duplicate_groups(self):
        with self.mutex:
            return find_duplicate_groups(list(self.records.values()), self.phash_index, self.max_hamming)

    def start_duplicate_review(self, ids, reference):
        with self.mutex:
            if self.review:
                current = self.review.get("reference")
                if (self.review.get("duplicate") and self.review["ids"] == list(ids)
                        and isinstance(current, dict) and current.get("kind") == reference.kind
                        and current.get("hash") == reference.hash):
                    return self.review
                raise ReviewConflict("An existing review can be resumed from the inbox.")
            wanted = sorted(ids)
            for group in find_duplicate_groups(list(self.records.values()), self.phash_index, self.max_hamming):
                if (sorted(c["id"] for c in group["duplicates"]) == wanted
                        and group["reference"]["kind"] == reference.kind
                        and group["reference"]["hash"] == reference.hash):
                    return self._save_review({"id": uuid4().hex, "first": None, "last": None, "duplicate": True,
                                              "ids": list(ids), "reference": dict(group["reference"]),
                                              "selected": ids[0], "view": "review", "decisions": {}})
            raise ReviewConflict("The duplicate group changed. Refresh Duplicates and compare again.")

    def _reference_hash(self):
        reference = self.review.get("reference")
        return reference.get("hash") if isinstance(reference, dict) else reference

    def _check_review(self, review_id, digest=None):
        if not self.review or self.review["id"] != review_id:
            raise ReviewConflict("This review has ended. Open the current inbox.")
        if self.review.get("publication"):
            raise ReviewConflict("Publication was confirmed. Resume it to finish.")
        reference = self.review.get("reference")
        ref_pending = isinstance(reference, dict) and reference.get("kind") == "pending"
        if (digest is not None and digest not in self.review["ids"]
                and not (ref_pending and digest == self._reference_hash())):
            raise ReviewConflict("This item is outside the saved review.")

    def update_review(self, review_id, *, view=None, selected=None):
        with self.mutex:
            self._check_review(review_id, selected)
            if selected and self.review.get("reference") and selected not in self._candidate_ids():
                raise ReviewConflict("Select a candidate photo or close comparison first.")
            changes = {"selected": selected} if selected is not None else {"view": view}
            return self._save_review({**self.review, **changes})

    def _candidate_ids(self):
        reference = self.review.get("reference")
        if not reference or isinstance(reference, dict):
            return self.review["ids"]
        return [i for i in self.review["ids"] if i != reference and self.records[i]["kind"] == "photo"]

    def set_reference(self, review_id, digest):
        with self.mutex:
            self._check_review(review_id, digest)
            if self.review["view"] != "review":
                raise ReviewConflict("Resume the review before changing the reference.")
            previous = self.review.get("reference")
            if digest == self._reference_hash():
                return self.review
            if digest is None:
                return self._save_review({**self.review, "reference": None})
            if self.review.get("duplicate"):
                # A duplicate review may re-pin any pending photo as the reference.
                if digest not in self.review["ids"] or self.records[digest]["kind"] != "photo":
                    raise ReviewConflict("Pin a pending photo of this review.")
                record = self.records[digest]
                reference = {"kind": "pending", "hash": digest, "name": record["name"],
                             "captured": record["captured"], "width": record.get("width"),
                             "height": record.get("height")}
                index = self.review["ids"].index(digest)
                candidate = self.review["ids"][index + 1] if index + 1 < len(self.review["ids"]) \
                    else self.review["ids"][index - 1]
                return self._save_review({**self.review, "reference": reference, "selected": candidate})
            photos = [i for i in self.review["ids"] if self.records[i]["kind"] == "photo"]
            if digest != self.review["selected"] or digest not in photos or len(photos) < 2:
                raise ReviewConflict("Pin the selected photo in a review with at least two photos.")
            index = photos.index(digest)
            candidate = photos[index + 1] if index + 1 < len(photos) else previous or photos[index - 1]
            return self._save_review({**self.review, "reference": digest, "selected": candidate})

    def decide(self, review_id, digest, change, *, advance_on_reject=False):
        with self.mutex:
            self._check_review(review_id, digest)
            if self.review["view"] != "review":
                raise ReviewConflict("Resume the review before changing an item.")
            if self.review.get("reference") and digest != self.review["selected"]:
                raise ReviewConflict("The comparison candidate changed. Check the selected photo.")
            # Store only differences from the staged metadata. Abort drops the entire overlay.
            field, value = next(iter(change.items()))
            if field == "year" and self.records[digest]["captured"] is not None:
                raise ReviewConflict("This item already has a capture date.")
            decisions = self.review["decisions"].copy()
            item = decisions.get(digest, {}).copy()
            selected = self.review["selected"]
            if advance_on_reject and change.get("rejected") and selected == digest and not item.get("rejected"):
                ids = self._candidate_ids()
                index = ids.index(digest)
                if index + 1 < len(ids):
                    selected = ids[index + 1]
            baseline = self.records[digest].get(field, 0 if field == "rating" else False)
            if value == baseline:
                item.pop(field, None)
            else:
                item[field] = value
            if item:
                decisions[digest] = item
            else:
                decisions.pop(digest, None)
            return self._save_review({**self.review, "decisions": decisions, "selected": selected})

    def review_original(self, review_id, digest):
        with self.mutex:
            self._check_review(review_id, digest)
            record = self.records[digest]
            extension = Path(record["name"]).suffix.lower()
            return self.items / digest / ("original" + extension), record["kind"]

    def end_review(self, review_id):
        with self.mutex:
            if self.review is None:
                return
            if self.review["id"] != review_id:
                raise ReviewConflict("A different review is open.")
            self._check_review(review_id)
            self._save_review(None)

    def archive_root(self):
        if self.archive is None or not self.archive.is_dir():
            raise ReviewConflict("Configure an existing yearly destination with PT2_ARCHIVE_DIR.")
        if publish.archive_overlaps(self.archive, [self.state, *self.sources]):
            raise ReviewConflict("Use a yearly destination separate from input and state directories.")
        return self.archive

    def check_archive_edit(self, year, name):
        if self.trash.pending_at(year, name):
            raise ReviewConflict("Complete the pending operation in Trash before editing this item.")
        job = (self.review or {}).get("publication")
        if job and any(entry.get("path") == f"{year}/{name}" and entry["id"] not in self.finalized
                       for entry in job["entries"]):
            raise ReviewConflict("Finish the interrupted publication before editing this item.")

    def remove_archive_item(self, year, name, version):
        with self.mutex:
            archive = self.archive_root()
            record = self.trash.entries.get(version)
            if record:
                if (year, name) != (record["year"], record["name"]):
                    raise ReviewConflict("The selected archive item changed.")
            else:
                self.check_archive_edit(year, name)
                record = self.trash.new_record(archive, year, name, version)
                digest = record["hash"]
                if self.review and digest in self.review["ids"] and digest not in self.finalized:
                    raise ReviewConflict("This item is also in your open review. Finish or abort that review first.")
                _, storage = self.trash.locations(archive, record)
                if storage.stat().st_dev != record["files"][0]["identity"][0]:
                    raise ReviewConflict("The year folder and local Trash must share a filesystem.")
                record = self.trash.save(record)
                self.finalized.add(digest)
            self.discard_trashed_stage(record["hash"])
            return self.trash.move(archive, record)

    def discard_trashed_stage(self, digest):
        if self.records.pop(digest, None):
            shutil.rmtree(self.items / digest)
            sync_directory(self.items)
        if self.selected == digest:
            write_json(self.state / "selection.json", {"id": None})
            self.selected = None

    def restore_archive_item(self, token):
        with self.mutex:
            if token not in self.trash.entries:
                raise FileNotFoundError("Unknown trash item")
            return self.trash.restore(self.archive_root(), self.trash.entries[token])

    def _summary(self, archive):
        stat = archive.stat()
        return publish.summary(self.review, [stat.st_dev, stat.st_ino])

    def publication_summary(self, review_id):
        with self.mutex:
            if not self.review or self.review["id"] != review_id:
                raise ReviewConflict("The saved review changed.")
            archive = self.archive_root()
            frozen = self.review.get("publication")
            data = frozen["summary"] if frozen else self._summary(archive)
            blocker = None
            if not frozen:
                try:
                    entries = publish.prepare_entries(self.review, self.records, archive)
                    publish.preflight(archive, entries)
                except (OSError, ValueError) as exc:
                    blocker = str(exc)
            # Send the ordered tiles and their decisions from the same snapshot as the token.
            tiles = []
            if not frozen:
                for digest in self.review["ids"]:
                    item = self.records[digest]
                    tile = {key: item[key] for key in ("id", "name", "kind", "captured", "preview")}
                    tile["rejected"] = self.review["decisions"].get(digest, {}).get("rejected", False)
                    if item["captured"] is None:
                        tile["year"] = self.review["decisions"].get(digest, {}).get("year")
                    tiles.append(tile)
            return {**data, "review_id": review_id, "items": tiles,
                    "destination": os.getenv("PT2_ARCHIVE_LABEL") or str(archive),
                    "blocker": blocker}

    def finish(self, review_id, token):
        # A scan may be reading or staging an original outside the state mutex.
        # Wait for its completion before allowing the confirmed operation to remove triage files.
        with self.mutex:
            receipt = self.history_dir / ("review-" + review_id + ".json")
            if not self.review or self.review["id"] != review_id:
                if receipt.is_file() and json.loads(receipt.read_text())["token"] == token:
                    return
                raise ReviewConflict("The saved review changed.")
            if self.worker.is_alive():
                raise ReviewConflict("Wait for the current scan to finish and try again.")
            archive = self.archive_root()
            job = self.review.get("publication")
            summary = job["summary"] if job else self._summary(archive)
            if token != summary["token"]:
                raise ReviewConflict("Review decisions changed. Check the summary again.")
            if not job:
                entries = publish.prepare_entries(self.review, self.records, archive)
                publish.preflight(archive, entries)
                scratch = Path(tempfile.mkdtemp(prefix=".pt2-publish-", dir=archive))
                marker = uuid4().hex
                write_json(scratch / "owner.json", marker)
                sync_directory(archive)
                job = {"summary": summary, "entries": entries, "scratch": scratch.name, "owner": marker}
                self._save_review({**self.review, "publication": job})
            scratch = archive / job["scratch"]
            complete = all(e["id"] in self.finalized for e in job["entries"])
            if not complete or scratch.exists():
                if scratch.is_symlink() or not (scratch / "owner.json").is_file() or json.loads(
                        (scratch / "owner.json").read_text()) != job["owner"]:
                    raise ReviewConflict("Reconnect the original publication destination to resume.")
            for entry in job["entries"]:
                digest = entry["id"]
                if digest not in self.finalized:
                    if entry["action"] == "published":
                        publish.publish_keeper(entry, self.items, archive, scratch)
                    write_json(self.history_dir / (digest + ".json"), entry)
                    self.finalized.add(digest)
                    if entry.get("phash_algo") == PHASH_ALGO and entry.get("phash"):
                        self.phash_index.append((int(entry["phash"], 16), entry))
                self.records.pop(digest, None)
                staged = self.items / digest
                if staged.exists():
                    shutil.rmtree(staged)
                    sync_directory(self.items)
                if scratch.is_dir():
                    for suffix in ("", ".xmp"):
                        (scratch / (digest + suffix)).unlink(missing_ok=True)
            write_json(receipt, summary)
            if self.selected in self.finalized:
                write_json(self.state / "selection.json", {"id": None})
                self.selected = None
            self._save_review(None)
            if scratch.exists():
                (scratch / "owner.json").unlink()
                scratch.rmdir()
                sync_directory(archive)
