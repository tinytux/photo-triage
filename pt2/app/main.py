import json
import mimetypes
import os
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Path as PathParam
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, PositiveInt, StrictBool

from . import album_metadata, albums
from .inbox import Inbox, ReviewConflict
from .media import review_rendition

FRONTEND_DIRECTORY = Path(__file__).resolve().parents[1] / "dist"
Digest = Annotated[str, PathParam(pattern=r"^[0-9a-f]{64}$")]


class HealthStatus(BaseModel):
    status: Literal["ok"] = "ok"


class ReviewRange(BaseModel, extra="forbid"):
    first: date
    last: date
    count: PositiveInt


class UndatedReview(BaseModel, extra="forbid"):
    undated: Literal[True]
    count: PositiveInt


class BurstReview(BaseModel, extra="forbid"):
    ids: Annotated[list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]], Field(min_length=3)]
    reference: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class DuplicateReference(BaseModel, extra="forbid"):
    kind: Literal["pending", "published", "rejected"]
    hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class DuplicateSelection(BaseModel, extra="forbid"):
    ids: Annotated[list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]], Field(min_length=1)]
    reference: DuplicateReference


class DuplicateReview(BaseModel, extra="forbid"):
    duplicate_group: DuplicateSelection


class ArchiveYear(BaseModel, extra="forbid"):
    year: Annotated[str, Field(pattern=r"^[1-9][0-9]{3}$")]


class EmptyTrash(BaseModel):
    items: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]]


class PublishConfirmation(BaseModel):
    token: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Rejection(BaseModel, extra="forbid"):
    rejected: StrictBool


class Favorite(BaseModel, extra="forbid"):
    favorite: StrictBool


class Rating(BaseModel, extra="forbid"):
    rating: Annotated[int, Field(strict=True, ge=0, le=5)]  # Zero clears the rating.


def create_app(frontend_directory: Path = FRONTEND_DIRECTORY, *, state: Path | None = None,
               sources: list[Path] | None = None, archive: Path | None = None) -> FastAPI:
    if sources is None:
        configured = json.loads(os.environ.get("PT2_SOURCES", '["/sources/phone", "/sources/received"]'))
        if not isinstance(configured, list) or not all(isinstance(p, str) and Path(p).is_absolute() for p in configured):
            raise ValueError("PT2_SOURCES must be a JSON list of absolute input directories")
        sources = [Path(p) for p in configured]
    if archive is None and os.environ.get("PT2_ARCHIVE"):
        archive = Path(os.environ["PT2_ARCHIVE"])
    folders = json.loads(os.environ.get("PT2_DEVICE_FOLDERS") or "{}")
    if not isinstance(folders, dict) or not all(Path(p).is_absolute() and ".." not in Path(p).parts
            and isinstance(label, str) and label.strip() for p, label in folders.items()):
        raise ValueError("PT2_DEVICE_FOLDERS must map absolute container folders to phone names.")
    try:
        max_hamming = int(os.environ.get("PT2_DUPLICATE_HAMMING_MAX") or "10")
    except ValueError:
        raise ValueError("PT2_DUPLICATE_HAMMING_MAX must be an integer between 0 and 64")
    if not 0 <= max_hamming <= 64:
        raise ValueError("PT2_DUPLICATE_HAMMING_MAX must be an integer between 0 and 64")
    inbox = Inbox(state or Path(os.environ.get("PT2_STATE", "/data")), sources, archive,
                  {Path(p): label.strip() for p, label in folders.items()}, max_hamming=max_hamming)

    @asynccontextmanager
    async def lifespan(app):
        inbox.open()
        try:
            with TemporaryDirectory(prefix="pt2-albums-") as cache:
                app.state.album_cache = Path(cache)
                yield
        finally:
            inbox.close()

    app = FastAPI(title="Photo Triage v2", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.exception_handler(ReviewConflict)
    async def review_conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.post("/api/reviews")
    def start_review(selection: ReviewRange | UndatedReview | BurstReview | DuplicateReview):
        if isinstance(selection, BurstReview):
            return inbox.start_burst(selection.ids, selection.reference)
        if isinstance(selection, DuplicateReview):
            return inbox.start_duplicate_review(selection.duplicate_group.ids, selection.duplicate_group.reference)
        if isinstance(selection, UndatedReview):
            return inbox.start_review(None, None, selection.count)
        if selection.last < selection.first:
            raise HTTPException(422, "The end day must follow or equal the start day.")
        return inbox.start_review(selection.first.isoformat(), selection.last.isoformat(), selection.count)

    @app.put("/api/reviews/{review_id}/view/{view}")
    def review_view(review_id: str, view: Literal["inbox", "review"]):
        return inbox.update_review(review_id, view=view)

    @app.put("/api/reviews/{review_id}/selection/{digest}")
    def review_selection(review_id: str, digest: Digest):
        return inbox.update_review(review_id, selected=digest)

    @app.put("/api/reviews/{review_id}/reference/{digest}")
    def pin_reference(review_id: str, digest: Digest):
        return inbox.set_reference(review_id, digest)

    @app.delete("/api/reviews/{review_id}/reference")
    def clear_reference(review_id: str):
        return inbox.set_reference(review_id, None)

    @app.patch("/api/reviews/{review_id}/items/{digest}")
    def decide(review_id: str, digest: Digest, change: Rejection | Favorite | Rating | ArchiveYear,
               advance_on_reject: bool = False):
        return inbox.decide(review_id, digest, change.model_dump(), advance_on_reject=advance_on_reject)

    @app.get("/api/reviews/{review_id}/items/{digest}/media")
    def review_media(review_id: str, digest: Digest, compatible: bool = False):
        original, kind = inbox.review_original(review_id, digest)
        if not original.is_file():
            raise HTTPException(404, "Staged media unavailable")
        if kind == "video" and not compatible:
            path = original
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        else:
            try:
                path = review_rendition(original, kind)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            mime = "image/jpeg" if kind == "photo" else "video/webm"
        return FileResponse(path, media_type=mime, headers={
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        })

    @app.get("/api/reviews/{review_id}/publication")
    def publication(review_id: str):
        return inbox.publication_summary(review_id)

    @app.post("/api/reviews/{review_id}/publication", status_code=204)
    def publish_review(review_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")],
                       confirmation: PublishConfirmation):
        try:
            inbox.finish(review_id, confirmation.token)
        except (OSError, ValueError) as exc:
            raise ReviewConflict(f"Publication incomplete. {exc}") from exc

    @app.delete("/api/reviews/{review_id}", status_code=204)
    def end_review(review_id: str):
        inbox.end_review(review_id)

    @app.get("/api/albums")
    def list_albums(year: Annotated[str | None, Query(pattern=r"^[0-9]{4}$")] = None):
        try:
            return albums.gallery(inbox.archive_root(), year)
        except OSError as exc:
            raise HTTPException(503, "Could not read the yearly folders.") from exc

    @app.patch("/api/albums/{year}/metadata")
    def edit_album_item(year: Annotated[str, PathParam(pattern=r"^[0-9]{4}$")], name: str,
                        v: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")], change: Favorite | Rating):
        try:
            with inbox.mutex:
                path = albums.find_media(inbox.archive_root(), year, name)
                inbox.check_archive_edit(year, name)
                return album_metadata.update(path, v, change.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(404, "This archive item is unavailable.") from exc
        except ValueError as exc:
            raise ReviewConflict(str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, "Could not save the XMP sidecar.") from exc

    @app.get("/api/trash")
    def trash_items():
        with inbox.mutex:
            entries = sorted(inbox.trash.entries.values(), key=lambda r: r["removed"], reverse=True)
            return [dict(id=r["id"], year=r["year"], name=r["name"], status=r["status"], removed=r["removed"])
                    for r in entries if r["status"] not in ("restored", "purged")]

    @app.post("/api/trash/empty")
    def empty_trash(selection: EmptyTrash):
        try:
            with inbox.mutex:
                return {"removed": inbox.trash.empty(inbox.archive_root(), selection.items)}
        except (OSError, ValueError) as exc:
            raise ReviewConflict(str(exc)) from exc

    @app.post("/api/albums/{year}/trash")
    def move_to_trash(year: Annotated[str, PathParam(pattern=r"^[0-9]{4}$")], name: str,
                      v: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")]):
        try:
            record = inbox.remove_archive_item(year, name, v)
            return {"id": record["id"], "status": record["status"]}
        except (OSError, ValueError) as exc:
            raise ReviewConflict(str(exc)) from exc

    @app.post("/api/trash/{token}/restore")
    def restore_from_trash(token: Digest):
        try:
            record = inbox.restore_archive_item(token)
            return {"year": record["year"], "name": record["target"]}
        except (OSError, ValueError) as exc:
            raise ReviewConflict(str(exc)) from exc

    @app.get("/api/albums/{year}/media")
    def album_media(year: Annotated[str, PathParam(pattern=r"^[0-9]{4}$")], name: str,
                    thumbnail: bool = False, compatible: bool = False):
        try:
            path = albums.find_media(inbox.archive_root(), year, name)
            kind = "video" if path.suffix.lower() in albums.VIDEOS else "photo"
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if thumbnail or kind == "photo" or compatible:
                cache = app.state.album_cache / albums.version(path, path.stat())
                cache.mkdir(exist_ok=True)
                path = review_rendition(path, kind, cache=cache, thumbnail=thumbnail)
                mime = "image/jpeg" if thumbnail or kind == "photo" else "video/webm"
        except FileNotFoundError as exc:
            raise HTTPException(404, "This archive item is unavailable.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return FileResponse(path, media_type=mime, headers={
            "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        })

    @app.get("/healthz")
    def health() -> HealthStatus:
        return HealthStatus()

    @app.get("/api/inbox")
    def items():
        return inbox.snapshot()

    @app.get("/api/duplicates")
    def duplicates():
        return {"groups": inbox.duplicate_groups()}

    @app.get("/api/scan")
    def scan_status():
        return inbox.scan_status()

    @app.post("/api/scan", status_code=202)
    def scan():
        inbox.start_scan()
        return inbox.scan_status()

    @app.put("/api/inbox/{digest}/selection", status_code=204)
    def select(digest: Digest):
        try:
            inbox.select(digest)
        except KeyError:
            raise HTTPException(404, "Unknown inbox item")

    @app.get("/api/inbox/{digest}/preview")
    def preview(digest: Digest):
        path = inbox.items / digest / "preview.jpg"
        if not path.is_file():
            raise HTTPException(404, "Preview unavailable")
        return FileResponse(path, media_type="image/jpeg")

    app.mount("/", StaticFiles(directory=frontend_directory, html=True), name="frontend")
    return app
