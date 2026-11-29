"""Read the flat archive as it exists on disk, including years predating v2."""
from datetime import date, datetime
import hashlib
from pathlib import Path
import re
import stat
from xml.etree import ElementTree as ET

from .media import PHOTOS, VIDEOS

YEAR = re.compile(r"[0-9]{4}")
MEDIA = PHOTOS | VIDEOS
XMP = "{http://ns.adobe.com/xap/1.0/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
SUBJECTS = ("{http://purl.org/dc/elements/1.1/}subject",
            "{http://ns.adobe.com/lightroom/1.0/}hierarchicalSubject")


def version(path, info):
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(f"{path}:{stamp}".encode(errors="surrogateescape")).hexdigest()


def metadata(path):
    for sidecar in (path.with_name(path.name + ".xmp"), path.with_suffix(".xmp")):
        if sidecar.is_symlink() or not sidecar.is_file():
            continue
        try:
            root = ET.parse(sidecar).getroot()
            value = root.findtext(".//" + XMP + "Rating")
            if value is None:
                value = next((e.get(XMP + "Rating") for e in root.iter() if XMP + "Rating" in e.attrib), "0")
            rating = int(value)
            favorite = any(li.text == "Favorite" for tag in SUBJECTS for group in root.iter(tag)
                           for li in group.iter(RDF + "li"))
            return {"rating": rating if 1 <= rating <= 5 else 0, "favorite": favorite}
        except (OSError, ValueError, ET.ParseError):
            return {"metadata_error": True}
    return {"rating": 0, "favorite": False}


def gallery(root: Path, year: str | None):
    current = str(date.today().year)
    selected = year or current
    albums = []
    items = []
    for directory in sorted(root.iterdir(), reverse=True):
        if not YEAR.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        records = []
        for path in directory.iterdir():
            if path.name.startswith(".") or path.suffix.lower() not in MEDIA:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                records.append((info.st_mtime_ns, path, info))
        records.sort(key=lambda r: (-r[0], r[1].name))
        cover = None
        for i, (_, path, info) in enumerate(records):
            if i and directory.name != selected:
                break
            item = {"name": path.name, "version": version(path, info),
                    "kind": "video" if path.suffix.lower() in VIDEOS else "photo"}
            if i == 0:
                cover = item
            if directory.name == selected:
                items.append({**item, "modified": datetime.fromtimestamp(info.st_mtime).astimezone().isoformat(),
                              **metadata(path)})
        albums.append({"year": directory.name, "count": len(records), "cover": cover})
    return {"albums": albums, "year": selected, "items": items}


def find_media(root, year, name):
    directory = root / year
    path = directory / name
    if (Path(name).name != name or name.startswith(".") or path.suffix.lower() not in MEDIA
            or directory.is_symlink() or path.is_symlink() or not path.is_file()):
        raise FileNotFoundError(name)
    return path
