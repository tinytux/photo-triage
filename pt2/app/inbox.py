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

from .media import PHOTOS, VIDEOS, capture_time, make_preview


def sync_directory(path: Path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path: Path, value):
    # A fixed temporary name is safe under the writer lock and reusable after a restart.
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def created_time(path):
    # GNU stat uses statx for birth time on Linux. "-" means the mount did not supply it.
    value = subprocess.check_output(["stat", "-c", "%w", "--", str(path)], text=True).strip()
    return None if value == "-" else value


def capture_order(record):
    return record["captured"] is None, record["captured"] or "", record["name"], record["id"]


class ReviewConflict(Exception):
    pass


class Inbox:
    def __init__(self, state: Path, sources: list[Path]):
        self.state = state.resolve()
        self.sources = sources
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
            self.items.mkdir(exist_ok=True)
            self.staging.mkdir(exist_ok=True)
            for partial in self.staging.glob("item-*"):
                if partial.is_dir() and not partial.is_symlink():
                    shutil.rmtree(partial)
            sync_directory(self.state)
            for path in self.items.glob("*/item.json"):
                record = json.loads(path.read_text())
                self.records[record["id"]] = record
            selection = self.state / "selection.json"
            if selection.exists():
                self.selected = json.loads(selection.read_text())["id"]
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

    def stage(self, path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("expected a regular file")
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            if fingerprint(before) != fingerprint(path.lstat()):
                raise ValueError("changed during scan")
            folder = self.items / digest
            known = self.records.get(digest)
            if known and str(path) in known["sources"]:
                return False
            if known:
                record = {**known, "sources": [*known["sources"], str(path)]}
                write_json(folder / "item.json", record)
            else:
                record = self.stage_new(path, source, before, digest)
        with self.mutex:
            self.records[digest] = record
        return known is None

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
            birth = created_time(path)
            if fingerprint(before) != fingerprint(path.lstat()):
                raise ValueError("changed during staging")
            captured, date_source = capture_time(original, path.name)
            record = {
                "version": 1, "id": digest, "name": path.name, "sources": [str(path)],
                "kind": "video" if path.suffix.lower() in VIDEOS else "photo",
                "size": before.st_size, "modified_ns": before.st_mtime_ns, "created": birth,
                "captured": captured, "date_source": date_source,
                "preview": make_preview(original, pending / "preview.jpg"),
            }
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
        return {"items": items, "selected": selected, "review": review}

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
                if (first, last, count) == (self.review["first"], self.review["last"], len(self.review["ids"])):
                    return self.review
                raise ReviewConflict("An existing review can be resumed from the inbox.")
            rows = sorted((r for r in self.records.values()
                           if r["captured"] and first <= r["captured"][:10] <= last),
                          key=capture_order)
            if len(rows) != count:
                raise ReviewConflict("The inbox changed. Check the new item count and start again.")
            ids = [r["id"] for r in rows]
            return self._save_review({"id": uuid4().hex, "first": first, "last": last,
                                      "ids": ids, "selected": ids[0], "view": "review", "decisions": {}})

    def _check_review(self, review_id, digest=None):
        if not self.review or self.review["id"] != review_id:
            raise ReviewConflict("This review has ended. Open the current inbox.")
        if digest is not None and digest not in self.review["ids"]:
            raise ReviewConflict("This item is outside the saved review.")

    def update_review(self, review_id, *, view=None, selected=None):
        with self.mutex:
            self._check_review(review_id, selected)
            changes = {"selected": selected} if selected is not None else {"view": view}
            return self._save_review({**self.review, **changes})

    def decide(self, review_id, digest, change):
        with self.mutex:
            self._check_review(review_id, digest)
            if self.review["view"] != "review":
                raise ReviewConflict("Resume the review before changing an item.")
            # Store only differences from the staged metadata. Abort drops the entire overlay.
            field, value = next(iter(change.items()))
            decisions = self.review["decisions"].copy()
            item = decisions.get(digest, {}).copy()
            baseline = self.records[digest].get(field, 0 if field == "rating" else False)
            if value == baseline:
                item.pop(field, None)
            else:
                item[field] = value
            if item:
                decisions[digest] = item
            else:
                decisions.pop(digest, None)
            return self._save_review({**self.review, "decisions": decisions})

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
            self._save_review(None)
