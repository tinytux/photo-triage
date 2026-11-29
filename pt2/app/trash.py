"""File-backed archive trash. An intent is durable before the first file moves."""
import hashlib
import json
import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path

from . import albums, publish


def identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path.name}")
    # Creating/removing hard links changes ctime, but retains these values.
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def folder(path, mode=0o700):
    if path.is_symlink():
        raise ValueError(f"Unexpected directory link: {path.name}")
    path.mkdir(mode=mode, exist_ok=True)
    publish.sync_dir(path.parent)
    return path


def matches(path, expected):
    try:
        return identity(path) == expected
    except (FileNotFoundError, ValueError):
        return False


class ArchiveTrash:
    def __init__(self, state):
        self.directory = state / "trash"
        self.entries = {}

    def open(self):
        folder(self.directory)
        for journal in self.directory.glob("*.json"):
            record = json.loads(journal.read_text())
            if not self.valid_record(journal.stem, record):
                raise ValueError(f"Invalid trash journal: {journal.name}")
            self.entries[journal.stem] = record

    @staticmethod
    def valid_record(token, record):
        # These fields become filesystem paths during recovery.
        def safe_name(name):
            return isinstance(name, str) and Path(name).name == name and not name.startswith(".") and bool(name)

        ids = (token, record.get("hash"))
        name = record.get("name")
        if (not all(isinstance(i, str) and len(i) == 64 and all(c in "0123456789abcdef" for c in i) for i in ids)
                or token != record.get("id") or not albums.YEAR.fullmatch(record.get("year", ""))
                or not safe_name(name) or not safe_name(record.get("target", name))):
            return False
        names = {"media": name, "appended": name + ".xmp", "stem": str(Path(name).with_suffix(".xmp"))}
        return all(p.get("role") in names and p.get("name") == names[p["role"]] for p in record["files"])

    def save(self, record, **change):
        updated = {**record, **change}
        publish.atomic_json(self.directory / (updated["id"] + ".json"), updated)
        self.entries[updated["id"]] = updated
        return updated

    def pending_at(self, year, name):
        return any(r["year"] == year and (
            (r["status"] == "moving" and r["name"] == name) or
            (r["status"] == "restoring" and r["target"] == name)
        ) for r in self.entries.values())

    def new_record(self, archive, year, name, version):
        path = albums.find_media(archive, year, name)
        before = path.stat()
        if albums.version(path, before) != version:
            raise ValueError("The archive item changed. Refresh before moving it to trash.")
        files = [{"role": "media", "name": name, "identity": identity(path)}]
        appended = path.with_name(name + ".xmp")
        stem = path.with_suffix(".xmp")
        for role, sidecar in (("appended", appended), ("stem", stem)):
            if not os.path.lexists(sidecar):
                continue
            shared = role == "stem" and any(p != path and p.stem == path.stem and
                     p.suffix.lower() in albums.MEDIA and p.is_file() for p in path.parent.iterdir())
            if shared and appended.exists():
                continue    # An appended sidecar already owns this asset's metadata.
            part = {"role": role, "name": sidecar.name, "identity": identity(sidecar)}
            if shared:
                part["shared_hash"] = digest(sidecar)
            files.append(part)
        content_hash = digest(path)
        if albums.version(path, path.stat()) != version:
            raise ValueError("The archive item changed during verification.")
        root = archive.stat()
        return {"id": version, "hash": content_hash, "year": year, "name": name, "status": "moving",
                "removed": datetime.now(timezone.utc).isoformat(), "files": files,
                "archive": [root.st_dev, root.st_ino]}

    def locations(self, archive, record):
        root = archive.stat()
        if [root.st_dev, root.st_ino] != record["archive"]:
            raise ValueError("Reconnect the original yearly destination to continue.")
        year = archive / record["year"]
        if year.is_symlink():
            raise ValueError("The year folder must not be a symlink.")
        trash = folder(archive / ".pt2-trash")
        return year, folder(trash / record["id"])

    def move(self, archive, record):
        if record["status"] != "moving":
            return record
        year, storage = self.locations(archive, record)
        for part in sorted(record["files"], key=lambda part: "shared_hash" not in part):
            source, stored = year / part["name"], storage / part["role"]
            if "shared_hash" in part:
                # Snapshot shared metadata independently of future edits to a sibling.
                if not stored.exists():
                    if not matches(source, part["identity"]):
                        raise ValueError("The shared sidecar changed.")
                    partial = storage / ".shared.partial"
                    partial.unlink(missing_ok=True)
                    try:
                        shutil.copy2(source, partial)
                        if digest(partial) != part["shared_hash"]:
                            raise ValueError("The shared sidecar changed during the move.")
                        with partial.open("rb") as stream:
                            os.fsync(stream.fileno())
                        os.replace(partial, stored)
                    finally:
                        partial.unlink(missing_ok=True)
                if stored.is_symlink() or digest(stored) != part["shared_hash"]:
                    raise ValueError("The saved shared sidecar changed.")
            else:
                if not matches(stored, part["identity"]):
                    if not matches(source, part["identity"]):
                        raise ValueError(f"Cannot locate the original {part['name']}.")
                    publish.install(source, stored)
                publish.sync_dir(storage)
                if matches(source, part["identity"]):
                    source.unlink()
                    publish.sync_dir(year)
        publish.sync_dir(storage)
        return self.save(record, status="trashed")

    @staticmethod
    def destination(year, name, part):
        path = year / name
        if part["role"] == "media":
            return path
        if part["role"] == "stem" and "shared_hash" not in part:
            return path.with_suffix(".xmp")
        return year / (name + ".xmp")

    def restore_name(self, year, record):
        reserved = set()
        while True:
            name = publish.choose_name(year, record["name"], record["hash"], reserved)
            # A legacy stem sidecar can belong to another asset in the same year.
            stem = (year / name).with_suffix(".xmp")
            parts = record["files"]
            writes_stem = any(p["role"] == "stem" and "shared_hash" not in p for p in parts)
            if (writes_stem or len(parts) == 1) and os.path.lexists(stem):
                continue
            if writes_stem and any(p.stem == Path(name).stem and p.suffix.lower() in albums.MEDIA
                                   for p in year.iterdir()):
                continue
            return name

    def restore(self, archive, record):
        if record["status"] == "moving":
            raise ValueError("Finish moving this item to trash before restoring it.")
        if record["status"] in ("purging", "purged"):
            raise ValueError("Permanent removal has started. This item cannot be restored.")
        if record["status"] == "restored":
            return record
        year, storage = self.locations(archive, record)
        if record["status"] == "cleaning":
            self.cleanup(storage, record)
            return self.save(record, status="restored")
        folder(year, mode=0o777)
        media = storage / "media"
        if not matches(media, record["files"][0]["identity"]) or digest(media) != record["hash"]:
            raise ValueError("The trashed media changed. Restore could not verify its original contents.")
        if record["status"] == "trashed":
            record = self.save(record, status="restoring", target=self.restore_name(year, record))
        else:
            # A user may have occupied the chosen name during a shutdown. Remove
            # only our surviving partial links before choosing a new name.
            links = [(storage / p["role"], self.destination(year, record["target"], p))
                     for p in record["files"]]
            if any(os.path.lexists(dest) and (dest.is_symlink() or not stored.samefile(dest))
                   for stored, dest in links):
                for stored, dest in links:
                    if not dest.is_symlink() and dest.exists() and stored.samefile(dest):
                        dest.unlink()
                publish.sync_dir(year)
                record = self.save(record, target=self.restore_name(year, record))
        # Install metadata first. Keep the trash links until the completion receipt
        # is durable, so an interrupted install can recognize its own files on retry.
        for part in reversed(record["files"]):
            stored = storage / part["role"]
            if "shared_hash" in part:
                valid = stored.is_file() and not stored.is_symlink() and digest(stored) == part["shared_hash"]
            else:
                valid = matches(stored, part["identity"])
            if not valid:
                raise ValueError(f"Trash contents changed: {part['name']}")
            publish.install(stored, self.destination(year, record["target"], part))
        publish.sync_dir(year)
        record = self.save(record, status="cleaning")
        self.cleanup(storage, record)
        return self.save(record, status="restored")

    def empty(self, archive, tokens):
        records = []
        for token in dict.fromkeys(tokens):
            record = self.entries.get(token)
            if not record or record["status"] not in ("trashed", "purging", "purged"):
                raise ValueError("Trash changed. Refresh before emptying it.")
            if record["status"] != "purged":
                records.append(record)
        for record in records:
            _, storage = self.locations(archive, record)
            if record["status"] == "trashed":
                record = self.save(record, status="purging")
            self.cleanup(storage, record)
            self.save(record, status="purged")
        return len(records)

    @staticmethod
    def cleanup(storage, record):
        for part in record["files"]:
            (storage / part["role"]).unlink(missing_ok=True)
        storage.rmdir()
        publish.sync_dir(storage.parent)
