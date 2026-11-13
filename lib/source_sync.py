#!/usr/bin/env python3
"""Durable, content-based synchronization. No Immich or network dependencies here.

The source trees are inputs only. A transaction contains its before/after inventories
and is durable before the first destination write. Originals are never hardlinked.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MEDIA = frozenset(".avif .bmp .gif .heic .heif .jp2 .jpe .jpeg .jpg .jxl .png .psd .raw .rw2 .svg .tif .tiff .webp .dng .cr2 .cr3 .nef .arw .raf .orf .pef .srw .3gp .3gpp .avi .flv .m4v .mkv .mov .mp4 .mts .m2ts .webm .wmv .mpg .mpeg".split())
VIDEO = frozenset(".3gp .3gpp .avi .flv .m4v .mkv .mov .mp4 .mts .m2ts .webm .wmv .mpg .mpeg".split())
YEAR = re.compile(r"[0-9]{4}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class SyncError(Exception):
    pass


class Conflict(SyncError):
    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__(f"{len(conflicts)} conflict(s); both copies are preserved. Use resolve before retrying.")


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".sync-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, ensure_ascii=True, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fsync_dir(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_json(path, default=None):
    try:
        with open(path) as stream:
            return json.load(stream)
    except FileNotFoundError:
        return copy.deepcopy(default)


def safe_path(root, relative):
    """Reject links and traversal, including links at the root or its ancestors."""
    root = Path(root)
    parts = PurePosixPath(relative).parts
    if (not relative or relative.startswith("/") or "\x00" in relative or
            any(x in ("", ".", "..") for x in relative.split("/"))):
        raise SyncError(f"Unsafe relative path: {relative!r}")
    if not root.is_absolute() or root.resolve() != root:
        raise SyncError(f"Root must be canonical, without symlinks: {root}")
    current = root
    for part in parts:
        current /= part
        if current.is_symlink():
            raise SyncError(f"Refusing symlink: {current}")
    return current


def fingerprint(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def describe(path):
    """Read a stable regular file; O_NOFOLLOW also protects the final component."""
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise SyncError(f"Not a regular file: {path}")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
    if fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(path.lstat()):
        raise SyncError(f"File changed while reading: {path}")
    return {"sha256": digest, "size": after.st_size, "mtime_ns": after.st_mtime_ns,
            "mode": stat.S_IMODE(after.st_mode)}


def same_entry(a, b):
    return (a or {}).get("sha256") == (b or {}).get("sha256")


def inventory(root):
    root = Path(root)
    if not root.exists():
        return {}
    safe_path(root, "check")
    result = {}
    def error(exc):
        raise exc
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=error):
        for name in dirs + files:
            p = Path(directory) / name
            if p.is_symlink():
                raise SyncError(f"Refusing symlink in archive: {p}")
        for name in sorted(files):
            if name.startswith(".photo-triage-copy-"):
                continue
            p = Path(directory) / name
            relative = p.relative_to(root).as_posix()
            result[relative] = describe(safe_path(root, relative))
    return result


def list_files(root):
    """List regular files without reading their content; reject unsafe trees."""
    root = Path(root)
    if not root.is_dir():
        raise SyncError(f"Collection unavailable: {root}")
    safe_path(root, "check")
    result = []
    def error(exc):
        raise exc
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=error):
        for name in dirs + files:
            path = Path(directory) / name
            if path.is_symlink():
                raise SyncError(f"Refusing symlink in collection: {path}")
        for name in sorted(files):
            if name.startswith('.photo-triage-copy-'):
                continue
            path = Path(directory) / name
            if not stat.S_ISREG(path.stat().st_mode):
                raise SyncError(f"Not a regular file: {path}")
            result.append(path.relative_to(root).as_posix())
    return sorted(result)


def companion_paths(path):
    p = PurePosixPath(path)
    return {"append": path + ".xmp", "stem": str(p.with_suffix(".xmp"))}


def file_paths(bundle):
    if bundle is None:
        return {}
    result = {bundle["path"]: bundle["files"]["original"]}
    for role, path in companion_paths(bundle["path"]).items():
        if role in bundle["files"]:
            result[path] = bundle["files"][role]
    return result


def bundles(files):
    result, used = {}, set()
    for path, entry in sorted(files.items()):
        if Path(path).suffix.lower() not in MEDIA:
            continue
        b = {"path": path, "media": True, "files": {"original": entry}}
        used.add(path)
        for role, companion in companion_paths(path).items():
            if companion in files:
                b["files"][role] = files[companion]
                used.add(companion)
        result[path] = b
    for path in sorted(files.keys() - used):
        result[path] = {"path": path, "media": False, "files": {"original": files[path]}}
    return result


def signature(bundle, include_path=True):
    if bundle is None:
        return None
    return ([bundle["path"]] if include_path else []) + [
        sorted([role, data["sha256"]] for role, data in bundle["files"].items())]


def rejected(bundle):
    return bundle is not None and bundle["path"].startswith(".deleted/")


def rejection(bundle):
    if bundle is None or rejected(bundle) or not bundle["media"]:
        return copy.deepcopy(bundle)
    result = copy.deepcopy(bundle)
    result["path"] = ".deleted/" + result["path"]
    return result


def match(entities, observed, side):
    remaining = dict(observed)
    matches = {}
    # Exact paths disambiguate existing duplicate content, which we preserve.
    for identity, entity in entities.items():
        previous = entity.get(side) or entity.get("w" if side == "a" else "a") or entity.get("last")
        if previous and previous["path"] in remaining:
            matches[identity] = remaining.pop(previous["path"])
    for identity, entity in entities.items():
        if identity in matches:
            continue
        previous = entity.get(side) or entity.get("w" if side == "a" else "a") or entity.get("last")
        candidates = [b for b in remaining.values() if previous and
                      b["files"]["original"]["sha256"] == previous["files"]["original"]["sha256"]]
        if len(candidates) == 1:
            matches[identity] = remaining.pop(candidates[0]["path"])
        else:
            matches[identity] = None
    return matches, remaining


def new_identity(side, path, entities):
    suffix = 0
    while True:
        seed = f"{side}:{path}" + (f":{suffix}" if suffix else "")
        identity = hashlib.sha256(seed.encode()).hexdigest()[:32]
        if identity not in entities:
            return identity
        suffix += 1


def merge(previous, archive_files, working_files, resolutions=None):
    """Merge bundles against separate baselines (unpublished imports stay dirty)."""
    entities = copy.deepcopy(previous)
    archive, working = bundles(archive_files), bundles(working_files)
    a, new_a = match(entities, archive, "a")
    w, new_w = match(entities, working, "w")
    # An orphan sidecar left by an external media deletion belongs to that media,
    # not a new independent file. Reject ambiguous edits instead of losing them.
    orphan_conflicts = []
    for identity, entity in entities.items():
        for side, actual, new in (("a", a, new_a), ("w", w, new_w)):
            old = entity.get(side) or entity.get("missing_" + side)
            if old and old["media"] and actual.get(identity) is None:
                entity["missing_" + side] = old
                for path, entry in file_paths(old).items():
                    if path == old["path"] or path not in new:
                        continue
                    if not same_entry(new[path]["files"]["original"], entry):
                        orphan_conflicts.append({"id": identity, "reason": "Deleted media has an edited orphan sidecar", "path": path})
                    del new[path]
    for path, ab in sorted(new_a.items()):
        wb = new_w.pop(path, None)
        if wb is None:
            candidates = [b for b in new_w.values() if b["files"]["original"]["sha256"] == ab["files"]["original"]["sha256"]]
            if len(candidates) == 1:
                wb = new_w.pop(candidates[0]["path"])
        identity = new_identity("archive", path, entities)
        entities[identity] = {"a": None, "w": None}
        a[identity], w[identity] = ab, wb
    for wb in new_w.values():
        identity = new_identity("working", wb["path"], entities)
        entities[identity] = {"a": None, "w": None}
        a[identity], w[identity] = None, wb
    conflicts, desired = orphan_conflicts, {}
    for identity, entity in entities.items():
        av, wv = a.get(identity), w.get(identity)
        old_a, old_w = entity.get("a"), entity.get("w")
        ac = signature(av) != signature(old_a)
        wc = signature(wv) != signature(old_w) or signature(old_a) != signature(old_w)
        # A removal is a rejection when a retained media copy exists. Missing
        # copies of an already rejected item stay missing (manual purging).
        aa = rejection(wv) if av is None and old_a and not rejected(old_a) and old_a["media"] else av
        ww = rejection(av) if wv is None and old_w and not rejected(old_w) and old_w["media"] else wv
        resolution = (resolutions or {}).get(identity)
        versions = {"a": signature(av), "w": signature(wv)}
        if resolution and resolution["versions"] == versions:
            chosen = aa if resolution["prefer"] == "archive" else ww
        elif ac and wc and signature(aa) != signature(ww):
            # On initial adoption, identical contents retain archive naming.
            if old_a is None and old_w is None and aa and ww and signature(aa, False) == signature(ww, False):
                chosen = aa
            else:
                conflicts.append({"id": identity, "archive": av, "working": wv,
                                  "versions": versions, "reason": "Both copies changed"})
                continue
        elif ac:
            chosen = aa
        elif wc:
            chosen = ww
        else:
            chosen = wv if old_w is not None else av
        desired[identity] = copy.deepcopy(chosen)
        entity["a"], entity["w"] = av, wv
        if chosen is not None:
            entity["last"] = chosen
        elif av or wv or old_a or old_w:
            entity["last"] = rejection(av or wv or old_w or old_a)
    if conflicts:
        raise Conflict(conflicts)
    return entities, desired


def flatten(desired):
    files = {}
    for bundle in desired.values():
        for path, entry in file_paths(bundle).items():
            if path in files and not same_entry(files[path], entry):
                raise Conflict([{"path": path, "reason": "Two assets need different contents at the same path"}])
            files[path] = entry
    return files


class LocalStore:
    """Writable destination with compare-before-write and recoverable transactions."""
    def __init__(self, root, state):
        self.root, self.state = Path(root), Path(state)
        safe_path(self.root, "check")
        safe_path(self.state, "check")

    def inventory(self):
        return inventory(self.root)

    def blob_path(self, digest):
        if not DIGEST.fullmatch(digest):
            raise SyncError("Invalid blob checksum")
        return safe_path(self.state, "blobs/" + digest)

    def receive(self, source, entry):
        target = self.blob_path(entry["sha256"])
        if target.exists():
            if not same_entry(describe(target), entry):
                raise SyncError(f"Corrupt cached blob: {target}")
            digest = hashlib.sha256()
            while block := source.read(1024 * 1024):
                digest.update(block)
            if digest.hexdigest() != entry["sha256"]:
                raise SyncError("Source content changed since planning")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".incoming-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            if not same_entry(describe(temporary), entry):
                raise SyncError("Transferred content did not match its checksum")
            os.replace(temporary, target)
            fsync_dir(target.parent)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def cache_file(self, path, entry):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise SyncError(f"Not a regular file: {path}")
            before = fingerprint(os.fstat(source.fileno()))
            self.receive(source, entry)
            if before != fingerprint(os.fstat(source.fileno())) or before != fingerprint(Path(path).lstat()):
                raise SyncError(f"Source changed during transfer: {path}")

    def copy_blob(self, path, entry):
        destination = safe_path(self.root, path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        safe_path(self.root, path)
        fd, temporary = tempfile.mkstemp(prefix=".photo-triage-copy-", dir=destination.parent)
        try:
            with os.fdopen(fd, "wb") as out, open(self.blob_path(entry["sha256"]), "rb") as source:
                shutil.copyfileobj(source, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            if not same_entry(describe(temporary), entry):
                raise SyncError("Cached content changed")
            # Working copies must remain editable even when inputs are read-only.
            os.chmod(temporary, (entry.get("mode", 0o644) & 0o666) | 0o600)
            os.utime(temporary, ns=(entry["mtime_ns"], entry["mtime_ns"]))
            os.replace(temporary, destination)
            fsync_dir(destination.parent)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def add_blob(self, path, entry):
        """Publish an addition exclusively; existing paths are never replaced."""
        target = safe_path(self.root, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_path(self.root, path)
        fd, temporary = tempfile.mkstemp(prefix='.photo-triage-copy-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as out, open(self.blob_path(entry['sha256']), 'rb') as source:
                shutil.copyfileobj(source, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            if not same_entry(describe(temporary), entry):
                raise SyncError('Cached content changed')
            os.chmod(temporary, (entry.get('mode', 0o644) & 0o666) | 0o600)
            os.utime(temporary, ns=(entry['mtime_ns'], entry['mtime_ns']))
            try:
                os.link(temporary, target, follow_symlinks=False)
            except FileExistsError:
                raise SyncError(f'Destination already exists: {path!r}') from None
            fsync_dir(target.parent)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def apply(self, transaction, before, after):
        if not re.fullmatch(r"[0-9a-f]{32}", transaction):
            raise SyncError("Invalid transaction identifier")
        journal_path = self.state / "transactions" / (transaction + ".json")
        journal = read_json(journal_path)
        if journal is None:
            current = self.inventory()
            if {p: e["sha256"] for p, e in current.items()} != {p: e["sha256"] for p, e in before.items()}:
                raise SyncError("Destination changed since planning; no files applied")
            journal = {"before": before, "after": after, "complete": False}
            # Back up only files about to be replaced/removed, as independent
            # verified copies. A full existing Immich checkpoint is also retained.
            backup = LocalStore(self.state / "checkpoints" / transaction, self.state)
            for path, entry in before.items():
                if not same_entry(entry, after.get(path)):
                    self.cache_file(safe_path(self.root, path), entry)
                    backup.copy_blob(path, entry)
            atomic_json(journal_path, journal)
        elif journal["before"] != before or journal["after"] != after:
            raise SyncError("Transaction does not match its journal")
        progress = journal_path.with_suffix(".progress")
        done = set()
        if progress.exists():
            contents = progress.read_bytes()
            if contents and not contents.endswith(b"\n"):
                end = contents.rfind(b"\n") + 1
                with open(progress, "rb+") as receipts:
                    receipts.truncate(end)
                    receipts.flush()
                    os.fsync(receipts.fileno())
                contents = contents[:end]
            for line in contents.decode().splitlines(keepends=True):
                if not line.endswith("\n"):
                    break  # A torn final append is inferred from file checksums.
                path = json.loads(line)
                if not isinstance(path, str) or path not in after:
                    raise SyncError("Invalid transaction progress record")
                done.add(path)
        # Check all paths on every retry, including completed operations. New or
        # externally changed files are never silently overwritten or removed.
        current = self.inventory()
        for path in current.keys() | before.keys() | after.keys():
            actual = current.get(path)
            old, new = before.get(path), after.get(path)
            if (journal["complete"] or path in done) and not same_entry(actual, new):
                raise SyncError(f"Completed transaction file changed: {path!r}")
            if not same_entry(actual, old) and not same_entry(actual, new):
                raise SyncError(f"Destination changed during transaction: {path!r}")
        for path, entry in sorted(after.items()):
            if not same_entry(current.get(path), entry):
                now = describe(safe_path(self.root, path)) if safe_path(self.root, path).exists() else None
                if not same_entry(now, before.get(path)):
                    raise SyncError(f"Destination changed before write: {path!r}")
                self.copy_blob(path, entry)
            if path not in done and not same_entry(before.get(path), entry):
                # Append a small durable receipt, not the whole year inventory
                # after every photo (which would produce quadratic disk writes).
                with open(progress, "a") as receipts:
                    receipts.write(json.dumps(path) + "\n")
                    receipts.flush()
                    os.fsync(receipts.fileno())
        # Publication always precedes removals, including kept -> .deleted moves.
        for path in sorted(before.keys() - after.keys()):
            target = safe_path(self.root, path)
            if target.exists():
                if not same_entry(describe(target), before[path]):
                    raise SyncError(f"Destination changed before removal: {path!r}")
                target.unlink()
                fsync_dir(target.parent)
        journal["complete"] = True
        atomic_json(journal_path, journal)


def parse_year(value):
    m = re.match(r"((?:19|20)[0-9]{2})[:-](\d{2})[:-](\d{2})", str(value))
    if m:
        try:
            dt.date(*map(int, m.groups()))
            return m[1]
        except ValueError:
            pass
    return None


def timestamp_filename_year(relative, timezone_name="UTC"):
    """Recognize the timestamp filename conventions found in the phone sources."""
    if not relative:
        return None
    path = PurePosixPath(relative)
    parents = [part.casefold() for part in path.parts[:-1]]
    extension = path.suffix.casefold()
    match = None
    if parents and parents[0] == "camera" and extension in (".jpg", ".jpeg"):
        # A three/four-digit prefix followed by Unix milliseconds.
        match = re.fullmatch(r"\d{3,4}(1\d{12})", path.stem)
    elif "threema" in parents and extension == ".gif":
        match = re.fullmatch(r"(1\d{12})", path.stem)
    elif parents and parents[0] == "camera" and extension == ".mp4":
        match = re.fullmatch(r"VivaCut_video_(1\d{12})_HD", path.stem, re.I)
    if not match:
        return None
    try:
        instant = dt.datetime.fromtimestamp(int(match[1]) // 1000, dt.timezone.utc)
        year = instant.astimezone(ZoneInfo(timezone_name)).year
    except (ValueError, OverflowError, OSError, ZoneInfoNotFoundError) as exc:
        raise SyncError(f"Invalid filename timestamp or timezone: {timezone_name}") from exc
    return str(year)


def filename_year(name, relative=None, timezone_name="UTC"):
    # Camera prefixes and delimited dates in messaging/screenshot filenames
    # (including Threema). Do not interpret dates embedded in random hashes.
    date = r"((?:19|20)\d{2})[-_]?(\d{2})[-_]?(\d{2})(?=$|[ _T.\-])"
    m = re.match(r"^(?:(?:IMG|VID|PXL|Screenshot|Screen[_ ]?recording)[-_ ]?)?" + date, name, re.I)
    if m is None:
        m = re.search(r"(?:^|[ _\-])" + date, name, re.I)
    if not m:
        return timestamp_filename_year(relative, timezone_name)
    year, first, second = m.groups()
    # Older Threema exports also use YYYYDDMM. Only the year is used here;
    # either valid ordering establishes it without guessing a month or day.
    return parse_year(f"{year}-{first}-{second}") or parse_year(f"{year}-{second}-{first}")


def metadata_years(paths, executable=None):
    if not paths:
        return {}
    executable = executable or os.environ.get("PHOTO_TRIAGE_EXIFTOOL", "exiftool")
    if shutil.which(executable) is None:
        raise SyncError("Managed imports require ExifTool (Debian/Ubuntu: libimage-exiftool-perl).")
    result = {}
    for offset in range(0, len(paths), 100):
        batch = [str(p) for p in paths[offset:offset + 100]]
        proc = subprocess.run([executable, "-json", "-DateTimeOriginal", "-CreationDate", "-CreateDate",
                               "-MediaCreateDate", "-TrackCreateDate", "--", *batch],
                              capture_output=True, text=True, check=False)
        try:
            records = json.loads(proc.stdout)
        except ValueError as exc:
            raise SyncError("ExifTool did not return metadata JSON") from exc
        for record in records:
            result[record["SourceFile"]] = next((year for key in (
                "DateTimeOriginal", "CreationDate", "CreateDate", "MediaCreateDate", "TrackCreateDate")
                if (year := parse_year(record.get(key)))), None)
    return result


def scan_sources(sources, cache, assignments, metadata_reader=metadata_years, timestamp_timezone="UTC",
                 verify_hashes=False):
    discovered, warnings, unknown, pending = [], [], [], []
    for source in sources:
        root = Path(source["path"])
        if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
            warnings.append(f"Source unavailable (scan incomplete): {source['id']}: {root}")
            continue
        errors = []
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=errors.append):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(directory) / d).is_symlink())
            for name in sorted(files):
                path = Path(directory) / name
                if path.suffix.lower() not in MEDIA or path.is_symlink():
                    continue
                relative = path.relative_to(root).as_posix()
                key = source["id"] + ":" + relative
                try:
                    safe_path(root, relative)
                    fp = fingerprint(path.stat())
                    cached = cache.get(key)
                    # A fingerprint is a practical cache key, not proof of content.
                    # Full verification is available for filesystems with unreliable
                    # identity or timestamps, or changes made outside this process.
                    if (not verify_hashes and cached and cached.get("fingerprint") == fp
                            and isinstance(cached.get("entry"), dict)
                            and re.fullmatch(r"[0-9a-f]{64}", cached["entry"].get("sha256", ""))
                            and cached["entry"].get("size") == fp[2]):
                        entry = cached["entry"].copy()
                    else:
                        entry = describe(path)
                    if fingerprint(path.stat()) != fp:
                        raise SyncError(f"File changed while scanning: {path}")
                    unchanged = cached and same_entry(cached["entry"], entry)
                    year = cached["year"] if unchanged else None
                    if unchanged and cached.get("timestamp_timezone") not in (None, timestamp_timezone):
                        year = None
                    item = {"source": source["id"], "relative": relative, "path": str(path), "entry": entry,
                            "year": year, "fingerprint": fp, "key": key}
                    discovered.append(item)
                    if len(discovered) % 1000 == 0:
                        print(f"Scanned {len(discovered)} source files...", file=sys.stderr, flush=True)
                    if not unchanged:
                        pending.append(item)
                except (OSError, SyncError) as exc:
                    warnings.append(f"Deferred {key}: {exc}")
        warnings.extend(f"Source scan incomplete: {error}" for error in errors)
    metadata = metadata_reader([Path(item["path"]) for item in pending])
    pending_keys = {i["key"] for i in pending}
    for item in discovered:
        prior = cache.get(item["key"], {})
        from_timestamp = bool(prior.get("timestamp_timezone"))
        if item["key"] in pending_keys:
            capture_year = metadata.get(item["path"])
            item["year"] = capture_year or filename_year(Path(item["path"]).name, item["relative"], timestamp_timezone)
            from_timestamp = not capture_year
        if item["year"] is None:
            item["year"] = filename_year(Path(item["path"]).name, item["relative"], timestamp_timezone)
            from_timestamp = True
        from_timestamp = (from_timestamp and bool(item["year"]) and
                          timestamp_filename_year(item["relative"], timestamp_timezone) == item["year"])
        assigned = assignments.get(item["key"])
        if assigned and assigned["sha256"] == item["entry"]["sha256"]:
            item["year"] = assigned["year"]
            from_timestamp = False
        record = {"fingerprint": item["fingerprint"], "entry": item["entry"], "year": item["year"]}
        if from_timestamp:
            record["timestamp_timezone"] = timestamp_timezone
        cache[item["key"]] = record
        if item["year"] is None:
            unknown.append({"source": item["source"], "path": item["relative"]})
    return discovered, warnings, unknown


def remember_content(state, year, bundle):
    if not bundle or not bundle["media"]:
        return
    digest = bundle["files"]["original"]["sha256"]
    known = state.setdefault("known", {}).setdefault(digest, {"year": year, "path": bundle["path"], "origins": []})
    known["rejected"] = bool(known.get("rejected") or rejected(bundle))


def refresh_known_locations(state):
    """Retain historical hashes, but follow explicit curated restores/renames."""
    locations = {}
    for year, data in state["years"].items():
        for entity in data.get("entities", {}).values():
            current = entity.get("w") or entity.get("last")
            if not current or not current["media"]:
                continue
            aliases = set(entity.get("hashes", []))
            for key in ("a", "w", "last", "missing_a", "missing_w"):
                bundle = entity.get(key)
                if bundle and bundle["media"]:
                    aliases.add(bundle["files"]["original"]["sha256"])
            entity["hashes"] = sorted(aliases)
            for digest in aliases:
                candidate = {"year": year, "path": current["path"],
                             "rejected": bool(entity.get("active_trash") or rejected(current))}
                if digest not in locations or (locations[digest]["rejected"] and not candidate["rejected"]):
                    locations[digest] = candidate
    for digest, location in locations.items():
        state["known"].setdefault(digest, {"origins": []}).update(location)


def import_candidates(state, year, entities, desired, items, cache_store=None):
    added, warnings = 0, []
    used = flatten(desired)
    imported = {}
    # Companion videos share the primary's year and collision suffix when a
    # camera supplies a still/video pair with the same source stem.
    groups = {}
    for item in items:
        p = Path(item["relative"])
        groups.setdefault((item["source"], str(p.with_suffix(""))), []).append(item)
    for group in sorted(groups.values(), key=lambda g: (g[0]["source"], g[0]["relative"])):
        group.sort(key=lambda i: (Path(i["relative"]).suffix.lower() in VIDEO, i["relative"]))
        primary = group[0]
        primary_known = state.setdefault("known", {}).get(primary["entry"]["sha256"])
        group_year = primary_known["year"] if primary_known else primary["year"]
        if group_year is None:
            group_year = next((i["year"] for i in group if i["year"]), None)
        stem = Path(primary_known["path"]).stem if primary_known else Path(primary["relative"]).stem
        parent = PurePosixPath(primary_known["path"]).parent if primary_known else PurePosixPath('.')
        if parent.parts and parent.parts[0] == '.deleted':
            parent = PurePosixPath(*parent.parts[1:])
        # Reserve all filenames in a pair before importing either member.
        collision = any((str(parent / (stem + Path(i["relative"]).suffix)) in used and
                         not same_entry(used[str(parent / (stem + Path(i["relative"]).suffix))], i["entry"])) or
                        (".deleted/" + str(parent / (stem + Path(i["relative"]).suffix)) in used and
                         not same_entry(used[".deleted/" + str(parent / (stem + Path(i["relative"]).suffix))], i["entry"]))
                        for i in group)
        if collision:
            suffix = "__" + primary["entry"]["sha256"]
            budget = 255 - len(suffix) - max(len(Path(i["relative"]).suffix.encode()) for i in group)
            stem = stem.encode('utf-8', 'surrogateescape')[:budget].decode('utf-8', 'ignore') + suffix
        for item in group:
            digest = item["entry"]["sha256"]
            known = state["known"].get(digest)
            if known:
                origin = {"source": item["source"], "path": item["relative"]}
                if origin not in known["origins"]:
                    known["origins"].append(origin)
                if digest in imported:
                    # Duplicate originals may carry different metadata on the two
                    # phones. Do not silently discard one phone's companion.
                    previous = imported[digest]
                    for role, name in companion_paths(item["path"]).items():
                        p = Path(name)
                        if not p.exists() and not p.is_symlink():
                            continue
                        if p.is_symlink():
                            raise SyncError(f"Refusing source sidecar symlink: {p}")
                        entry = describe(p)
                        if role in previous["files"] and not same_entry(previous["files"][role], entry):
                            raise Conflict([{"path": item["relative"], "reason": "Duplicate originals have conflicting source sidecars"}])
                        previous["files"][role] = entry
                        if cache_store:
                            cache_store.cache_file(p, entry)
                    used.update(file_paths(previous))
                continue
            if group_year != year:
                continue
            target = str(parent / (stem + Path(item["relative"]).suffix))
            b = {"path": target, "media": True, "files": {"original": item["entry"]}}
            if primary_known and primary_known.get("rejected"):
                b["path"] = ".deleted/" + target
            try:
                companions = []
                for role, name in companion_paths(item["path"]).items():
                    p = Path(name)
                    if p.exists() or p.is_symlink():
                        if p.is_symlink():
                            raise SyncError(f"Refusing source sidecar symlink: {p}")
                        entry = describe(p)
                        b["files"][role] = entry
                        companions.append((p, entry))
                for path, entry in file_paths(b).items():
                    if path in used and not same_entry(used[path], entry):
                        raise Conflict([{"path": path, "reason": "Conflicting companion metadata"}])
                if cache_store:
                    cache_store.cache_file(item["path"], item["entry"])
                    for path, entry in companions:
                        cache_store.cache_file(path, entry)
            except Conflict:
                raise
            except (OSError, SyncError) as exc:
                warnings.append(f"Deferred {item['key']}: {exc}")
                continue
            identity = uuid.uuid4().hex
            desired[identity] = b
            imported[digest] = b
            entities[identity] = {"a": None, "w": None, "last": b}
            used.update(file_paths(b))
            remember_content(state, year, b)
            state["known"][digest]["origins"].append({"source": item["source"], "path": item["relative"]})
            added += 1
    return added, warnings
