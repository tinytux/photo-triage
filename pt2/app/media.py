"""Local capture-date lookup, dimensions, perceptual hashes and small Day Grid previews."""
import fcntl
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

import imagehash
from PIL import Image

PHOTOS = set(".jpg .jpeg .jpe .png .webp .gif .bmp .tif .tiff .heic .heif .avif .dng".split())
VIDEOS = set(".mp4 .mpeg .mpg .mov .m4v .mkv .webm .avi .mts .m2ts .3gp .wmv".split())
DATE_TAGS = ("DateTimeOriginal", "CreationDate", "CreateDate", "MediaCreateDate", "TrackCreateDate")
# Common camera and messaging names, e.g. PXL_20261003_112233 and IMG-20260918-WA0001.
FILENAME_DATE = re.compile(
    r"(?<![a-z0-9])((?:19|20)\d\d)[-_]?(\d\d)[-_]?(\d\d)(?!\d)"
    r"(?:[T _-](\d\d)[:.-]?(\d\d)[:.-]?(\d\d))?", re.I
)


def original_capture(value, subsecond):
    # Date formatting can fill in missing clock fields. Preserve day-only precision.
    match = re.fullmatch(r"(\d{4})[:-](\d{2})[:-](\d{2})(?:[ T](\d{2}:\d{2})(?::(\d{2}))?"
                         r"(?:\.(\d+))?(?:Z|[+-]\d{2}:?\d{2})?)?", str(value).strip())
    if not match:
        raise ValueError("Unrecognized original capture time")
    year, month, day, clock, second, fraction = match.groups()
    date = f"{year}-{month}-{day}"
    if second is None:
        return datetime.fromisoformat(date).date().isoformat()
    stamp = datetime.fromisoformat(f"{date}T{clock}:{second}").isoformat()
    digits = str(subsecond or fraction or "").strip()
    fraction = digits[:9].rstrip("0") if re.fullmatch(r"[0-9]+", digits) else ""
    return stamp + "." + fraction if fraction else stamp


def capture_metadata(path: Path, filename: str):
    width = height = None
    try:
        result = subprocess.run(
            ["exiftool", "-json", "-api", "QuickTimeUTC=1", "-d", "%Y-%m-%dT%H:%M:%S",
             "-DateTimeOriginal#", *["-" + tag for tag in DATE_TAGS[1:]], "-SubSecTimeOriginal", "-SerialNumber", "-BodySerialNumber",
             "-ImageWidth", "-ImageHeight",
             "-api", "structformat=jsonq", "--", str(path)],
            capture_output=True, timeout=30,
        )
        rows = json.loads(result.stdout)
        try:
            width, height = int(rows[0]["ImageWidth"]), int(rows[0]["ImageHeight"])
        except (KeyError, TypeError, ValueError):
            width = height = None
        for tag in DATE_TAGS:
            value = rows[0].get(tag)
            if value:
                try:
                    if tag == "DateTimeOriginal":
                        stamp = original_capture(value, rows[0].get("SubSecTimeOriginal"))
                    else:
                        stamp = datetime.fromisoformat(value).isoformat()
                    serial = str(rows[0].get("BodySerialNumber") or rows[0].get("SerialNumber") or "").strip()
                    if not serial.strip("0") or serial.lower() in ("unknown", "none", "n/a"):
                        serial = None
                    return stamp, tag, serial, width, height
                except ValueError:
                    continue
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        pass

    match = FILENAME_DATE.search(Path(filename).stem)
    if match:
        try:
            stamp = datetime(*(int(part or 0) for part in match.groups()))
            return (stamp.isoformat() if match[4] else stamp.date().isoformat()), "filename", None, width, height
        except ValueError:
            pass
    return None, None, None, width, height


# 64-bit DCT perceptual hash via the imagehash library (Pillow), hash_size=8.
PHASH_ALGO = "imagehash-phash-8"


def perceptual_hash(path: Path):
    """Versioned visual fingerprint of a photo, or None when Pillow cannot decode it."""
    try:
        with Image.open(path) as image:
            return str(imagehash.phash(image))
    except Exception:
        return None


def make_preview(original: Path, preview: Path) -> bool:
    try:
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
             "-threads", "1", "-i", str(original), "-map", "0:v:0", "-frames:v", "1",
             "-vf", "scale=320:240:force_original_aspect_ratio=decrease", "-threads", "1",
             "-q:v", "4", str(preview)], capture_output=True, timeout=45,
        )
        if result.returncode == 0 and preview.is_file() and preview.stat().st_size:
            with preview.open("rb") as image:
                os.fsync(image.fileno())
            return True
    except subprocess.TimeoutExpired:
        pass
    preview.unlink(missing_ok=True)
    return False


def review_rendition(original: Path, kind: str, *, cache: Path | None = None, thumbnail: bool = False) -> Path:
    """Produce a browser-sized photo or compatible video only when requested."""
    video = kind == "video" and not thumbnail
    if thumbnail:
        filename, size = "thumb.jpg", (320, 240)
    elif video:
        filename, size = "playback.webm", (1280, 720)
    else:
        filename, size = "large.jpg", (2048, 2048)
    target = (cache or original.parent) / filename
    # Use a local lock for gallery renditions, including when the archive is read-only.
    with original.open("rb") as source, (target.parent / ".rendition.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.is_file():
            return target
        temporary = target.with_stem(target.stem + ".partial")
        scale = f"scale='min({size[0]},iw)':'min({size[1]},ih)':force_original_aspect_ratio=decrease"
        if video:
            scale += ":force_divisible_by=2"
            encoding = ["-map", "0:a:0?", "-c:v", "libvpx-vp9", "-deadline", "realtime",
                        "-cpu-used", "8", "-crf", "36", "-b:v", "0", "-pix_fmt", "yuv420p",
                        "-c:a", "libopus"]
        else:
            encoding = ["-frames:v", "1", "-q:v", "2"]
        try:
            # Seekable stdin avoids opening paths or network resources referenced inside media.
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "error", "-protocol_whitelist", "fd",
                 "-threads", "2", "-i", "fd:", "-map", "0:v:0", "-vf", scale, *encoding,
                 "-threads", "2", str(temporary)],
                stdin=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=900 if video else 60, check=True,
            )
            if not temporary.stat().st_size:
                raise ValueError("No decodable picture or video stream")
            os.replace(temporary, target)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Could not prepare a large preview for this file") from exc
        finally:
            temporary.unlink(missing_ok=True)
    return target
