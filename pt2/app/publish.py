"""Publish one confirmed review to a flat directory per capture year."""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .media import PHASH_ALGO


def storage_location(path, mounts):
    """Locate a bind-mounted directory within its underlying filesystem."""
    path = path.resolve()
    for mount, device, root in mounts:
        if path.is_relative_to(mount):
            return device, root / path.relative_to(mount)
    raise ValueError("Unable to identify the storage mount")


def archive_overlaps(archive, directories):
    # Inside Docker, two unrelated mountpoint names can map to nested host paths.
    mounts = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        _, _, device, root, mount, *_ = line.split()
        def unescape(value):
            return Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value))
        mounts.append((unescape(mount), device, unescape(root)))
    mounts.sort(key=lambda m: len(m[0].parts), reverse=True)
    dev, target = storage_location(archive, mounts)
    for path in directories:
        other_dev, other = storage_location(path, mounts)
        if dev == other_dev and (target.is_relative_to(other) or other.is_relative_to(target)):
            return True
    return False


def summary(review, destination):
    rejected = sum(d.get("rejected", False) for d in review["decisions"].values())
    # Bind confirmation to the exact decisions, even when edits leave counts unchanged.
    encoded = json.dumps([review["id"], review["ids"], review["decisions"], destination],
                         sort_keys=True, separators=(",", ":")).encode()
    return {"keep": len(review["ids"]) - rejected, "reject": rejected,
            "token": hashlib.sha256(encoded).hexdigest()}


def sidecar(rating, favorite):
    subject = "<dc:subject><rdf:Bag><rdf:li>Favorite</rdf:li></rdf:Bag></dc:subject>" if favorite else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            f'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            f'<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/" xmp:Rating="{rating}">'
            f'{subject}</rdf:Description></rdf:RDF></x:xmpmeta>\n').encode()


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_dir(path.parent)


def choose_name(directory, name, digest, reserved):
    # Reserve the media and its appended XMP as a pair. A dangling symlink also occupies a name.
    candidate = name
    n = 0
    while (len(os.fsencode(candidate + ".xmp")) > 255 or
           any((directory / f) in reserved or os.path.lexists(directory / f)
               for f in (candidate, candidate + ".xmp"))):
        n += 1
        suffix = "" if n == 1 else f"-{n}"
        extension = Path(name).suffix
        # Keep both the archive filename and its sidecar within a filesystem component.
        stem = os.fsencode(Path(name).stem)[:180].decode(errors="ignore")
        candidate = f"{stem}__{digest[:12]}{suffix}{extension}"
    reserved.update((directory / candidate, directory / (candidate + ".xmp")))
    return candidate


def prepare_entries(review, records, archive):
    entries = []
    reserved = set()
    for digest in review["ids"]:
        item = records[digest]
        decisions = review["decisions"].get(digest, {})
        entry = {"id": digest, "name": item["name"], "sources": item["sources"],
                 "modified_ns": item["modified_ns"],
                 "review": review["id"], "action": "rejected"}
        if item.get("phash"):
            entry["phash_algo"] = item.get("phash_algo") or PHASH_ALGO
            entry["phash"] = item["phash"]
        if item.get("width") is not None:
            entry["width"], entry["height"] = item["width"], item.get("height")
        if not decisions.get("rejected"):
            year = item["captured"][:4] if item["captured"] else decisions.get("year")
            if not year:
                raise ValueError(f"Assign a year to {item['name']} or reject it before publishing.")
            if not (len(year) == 4 and year.isascii() and year.isdigit()) or Path(item["name"]).name != item["name"]:
                raise ValueError("Invalid capture year or filename")
            directory = archive / year
            if directory.is_symlink():
                raise ValueError("The year directory must not be a symlink")
            name = choose_name(directory, item["name"], digest, reserved)
            entry.update(action="published", path=str(Path(year) / name),
                         rating=decisions.get("rating", item.get("rating", 0)),
                         favorite=decisions.get("favorite", item.get("favorite", False)))
        entries.append(entry)
    return entries


def preserve_modified(path, entry):
    os.utime(path, ns=(path.stat().st_atime_ns, entry["modified_ns"]))
    if path.stat().st_mtime_ns != entry["modified_ns"]:
        raise ValueError("The destination cannot preserve the input Modified time exactly.")


def preflight(archive, entries):
    keepers = [entry for entry in entries if entry["action"] == "published"]
    if keepers:
        with tempfile.TemporaryDirectory(dir=archive, prefix=".pt2-probe-") as scratch:
            work = Path(scratch)
            probe = work / "original"
            probe.write_bytes(b"")
            os.link(probe, work / "linked")
            sync_dir(work)
            for entry in keepers:
                preserve_modified(probe, entry)


def install(temporary, destination):
    # A surviving hard link identifies our own partial install after a crash.
    try:
        os.link(temporary, destination)
    except FileExistsError:
        if destination.is_symlink() or not temporary.samefile(destination):
            raise ValueError(f"Destination is occupied: {destination.name}")


def publish_keeper(entry, items, archive, scratch):
    digest = entry["id"]
    destination = archive / entry["path"]
    directory = destination.parent
    if directory.is_symlink():
        raise ValueError("The year directory must not be a symlink")
    directory.mkdir(exist_ok=True)
    sync_dir(archive)
    media = scratch / digest
    xmp = scratch / (digest + ".xmp")
    # Write to a separate partial first. A cached ready file is never truncated after linking.
    reused = media.exists()
    if not reused:
        partial = scratch / "copy.partial"
        original = items / digest / ("original" + Path(entry["name"]).suffix.lower())
        with original.open("rb") as source, partial.open("w+b") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
            output.seek(0)
            if hashlib.file_digest(output, "sha256").hexdigest() != digest:
                raise ValueError(f"Failed to verify {entry['name']}")
            preserve_modified(partial, entry)
            os.fsync(output.fileno())
        os.replace(partial, media)
    if reused:
        with media.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("A partially installed keeper changed during publication")
        if media.stat().st_mtime_ns != entry["modified_ns"]:
            raise ValueError("A partially installed keeper changed its Modified time")
    if not xmp.exists():
        partial = scratch / "sidecar.partial"
        with partial.open("wb") as output:
            output.write(sidecar(entry["rating"], entry["favorite"]))
            output.flush()
            os.fsync(output.fileno())
        os.replace(partial, xmp)
    if xmp.read_bytes() != sidecar(entry["rating"], entry["favorite"]):
        raise ValueError("A partially installed sidecar changed during publication")
    sync_dir(scratch)
    install(xmp, Path(str(destination) + ".xmp"))
    install(media, destination)
    sync_dir(directory)
