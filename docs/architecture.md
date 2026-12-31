# Photo Triage architecture

The laptop hosts one Compose project. FastAPI serves the React Day Grid, Contact sheet, and inbox API from the same loopback address. One background thread scans on startup or when the reviewer clicks **Scan again**. The reviewer can browse staged items while the scan runs.

```mermaid
flowchart LR
    Input["Read-only input folders"] --> Scanner["Scanner, ExifTool and FFmpeg"]
    Scanner --> Data["Local state directory"]
    Browser["Day Grid and Large preview"] --> API["FastAPI"]
    API --> Data
    API --> Publisher["Publication journal and hash history"]
    Publisher --> Archive["Writable yearly folders and XMP sidecars"]
    API --> Scanner
```

## Inbox state and recovery

- `app/inbox.py` reads regular media files recursively, skips symlinks and identifies identical bytes by SHA-256. For a new item it copies and verifies the original, records source paths and Modified time, and renames its completed staging directory into `/data/items/<sha256>/`. Duplicate content under a new path adds a source reference. Source removal has no effect on staged items.
- Each item directory contains `original.<extension>`, `item.json`, and a small `preview.jpg` when decoding succeeds. The JSON records the first source’s modification time in nanoseconds. Capture dates used for display are separate from the filesystem Modified time.
- `app/media.py` reads capture metadata with ExifTool, then tries a dated camera or messaging filename. Items without a usable capture date appear under **Undated**. A review started from this group has null date bounds and snapshots only undated IDs. Each keeper needs a four-digit `year` in its review decisions. The publisher uses this year for the output path and leaves the capture date unknown. Embedded camera-local times retain their wall-clock date. QuickTime UTC timestamps use the configured timezone (default UTC). FFmpeg generates a JPEG thumbnail for photos and a frame for videos. An unavailable preview leaves the item visible and selectable.
- `app/bursts.py` derives ordered burst IDs from the pending snapshot using the embedded original camera clock and a serial or configured `PT2_DEVICE_FOLDERS` label. The scan thread enriches eligible version-1 photos from staged originals. Day Grid counts all files and renders each group inline. Starting a burst review validates the ordered IDs under the writer lock and saves the reference, candidate, and membership together in the existing review journal. [Grouping rules and configuration](day-grid-bursts.md)
- `app/duplicates.py` derives possible-duplicate groups on demand: `app/media.py` fingerprints each scanned photo with the imagehash library (64-bit pHash stored in version-3 `item.json`), pending photos are grouped by Hamming distance up to `PT2_DUPLICATE_HAMMING_MAX` (default 10/64), and finalized receipts contribute published or rejected matches. `GET /api/duplicates` feeds the Duplicates view; starting a duplicate review (`duplicate_group` selection) snapshots the pending copies plus the pinned reference in the existing review journal, and the reference may be served from a pending item or a year folder. A match is a suggestion only; exact SHA-256 stays the file identity. [Matching rules and configuration](day-grid-duplicates.md)
- `selection.json` stores the selected content hash. Restart loads the item records and selection, discards unfinished copies in `.pt2-staging/`, and scans again. The app uses atomic JSON replacement and an exclusive writer lock on the state directory. Keep this directory on a local filesystem that supports file locking and atomic rename.
- `review.json` holds one active review. It records the inclusive dates, ordered content hashes, selected hash, last view (inbox or review), and draft decisions. The `decisions` object maps an item hash to changed `rating` (0–5, with 0 for unrated), `favorite`, and/or `rejected` fields. A missing field inherits the item metadata or the default of unrated, unfavorited, and kept. Older reviews with no decisions field open with an empty draft. Starting a review checks the displayed count and snapshots the range under the scanner’s state lock. Since scans only add items, a changed count triggers a fresh preview. Each decision, position, or view change atomically replaces the file. Aborting a review writes JSON null and releases the range. A review journal from the legacy token-confirmed build (a `publication` job whose summary contains a `token`) is discarded on load; staged media and history receipts stay intact. [Decision record 0004](decisions/0004-contact-sheet-idempotent-publish.md)
- `GET /api/inbox` lists items in capture order and returns the saved review. `POST /api/reviews` starts the range. View changes, tile selections and aborting the session use its review ID so a stale tab cannot modify a later session.
- `GET /api/scan` reports progress and read errors. `POST /api/scan` starts a scan or returns progress for the active scan. The per-item preview and selection endpoints use the content hash. Day Grid serves JPEG thumbnails.
- The review surface is the contact sheet in `pt2/frontend/src/ContactSheet.tsx`; `LargePreview.tsx` renders as an overlay opened with Enter (Esc closes it). `PATCH /api/reviews/{review_id}/items/{digest}` sets one explicit decision on an item in the open review. The server merges it with the existing draft under the writer lock, so retrying a change is safe. The overlay keyboard shortcut sends a new rejection with `advance_on_reject=true` so the rejection and next selection are saved in one atomic draft update. The UI acknowledges the change after the write succeeds.
- Pinned comparison stores the optional reference hash and the right-hand candidate (`selected`) in the same `review.json` write. Older drafts without a reference use Large preview. Pinning, replacing, or clearing the reference changes navigation only. Comparison restricts navigation to other photos in the saved review and applies edits to the selected candidate. The publisher uses the full review and its existing decisions.
- The review-scoped media endpoint serves an on-demand JPEG up to 2048 pixels on each side or a seekable video from the staged original. If the browser cannot play that video, it requests a local WebM conversion. FFmpeg caches completed renditions beside the staged original. Failed decodes leave the thumbnail and review controls available.

## Publication and recovery

`GET /api/reviews/{review_id}/publication` returns a summary only: keep/reject counts, per-year destination breakdown, destination label, and any blocker (for example an undated keeper without an assigned year, or a timestamp the destination cannot reproduce). The matching POST takes no body and starts the per-item idempotent publish loop. The first call snapshots the entries and scratch directory into the `publication` job in `review.json`; each item is skipped once its hash is finalized in `/data/history/`. After interruption the review offers Resume publication, which continues the same loop. The contact sheet already shows every Keep/Reject decision, so no confirmation grid is rendered. [Decision record 0004](decisions/0004-contact-sheet-idempotent-publish.md)

`app/publish.py` verifies each keeper’s SHA-256 and exact filesystem Modified time in a private working directory on the archive filesystem. It installs the media and appended `.xmp` sidecar with hard links, preserving existing files. Colliding names receive a content-hash suffix. The destination must support hard links and directory fsync. Ratings use XMP Rating and favorites use the Favorite subject keyword.

`/data/history/<sha256>.json` records the outcome and source references before staged media are removed. A keeper receipt also records the relative output path and metadata. Scans and publish retries skip finalized hashes even when a yearly copy has been manually deleted. A review receipt acknowledges repeat confirmation after a lost response. Keep the history alongside the rest of the persistent state when changing hosts.

## Accepted years

The **Year albums** gallery reads the configured archive through `GET /api/albums`. It lists direct four-digit year folders and counts supported regular media files, including years without publication receipts. The selected year defaults to the current year in the configured timezone. The most recently modified item supplies each cover. A refresh rereads the folders and the selected year’s XMP sidecars. An appended sidecar takes precedence over a matching stem sidecar.

`app/albums.py` handles discovery and ratings. `frontend/src/YearAlbums.tsx` displays covers, the selected grid and media previews. The gallery serves local photos and seekable videos under `/api/albums/{year}/media`. FFmpeg writes thumbnails and compatible renditions to a temporary container cache keyed by the archive file’s identity and timestamps. Album browsing leaves the archive, inbox and publication history intact.

The gallery saves an explicit rating or favorite through `PATCH /api/albums/{year}/metadata`, checking the selected media version and serializing the edit with publication. It merges the changed XMP property into the sidecar and installs the update by atomic rename. An asset with a shared legacy stem sidecar receives its own appended sidecar on edit. Large preview uses the same keyboard shortcuts and saves changes to its review draft.

### Archive trash and recovery

`app/trash.py` stores one inspectable JSON journal per removal under `/data/trash/`. It records the archive identity, year, original filename, media SHA-256, Modified time, companion files, and operation status. Scans load these hashes alongside publication history, including after restore. This also protects keepers from years created before v2. An identical pending inbox copy is retired. If it belongs to an active unfinalized review, finish or abort that review first.

The archive holds the bytes under `.pt2-trash/<removal-id>/` on the same filesystem as the year folder. The confirmed move creates durable hard links before unlinking originals. A shared legacy XMP is snapshotted for the removed asset and remains available to its sibling. Restore verifies the media hash and installs the media and metadata without overwriting existing files. A collision uses a hash-suffixed filename. Both operations are journaled. After a restart, **Trash** offers **Resume move** or **Resume restore** for interrupted operations. A completed restore retains its journal, so retrying it respects later manual deletions.

**Empty trash** submits the removal IDs shown in the confirmation count. Under the inbox lock, each eligible entry goes from `trashed` to `purging` before its private files are removed, then to `purged` after directory cleanup. Repeating the operation completes interrupted cleanup. The JSON journal retains the content hash for future scans. Completed removals disappear from the Trash view.

## Where to change what

| Area | Location |
| --- | --- |
| API and serving the frontend | [`pt2/app/`](../pt2/app/) |
| Browser UI, TypeScript, and Vite | [`pt2/frontend/`](../pt2/frontend/) |
| Build stages, runtime, and test container | [Dockerfile](../pt2/Dockerfile) and [Compose configuration](../pt2/compose.yaml) |
| API and browser tests | [`pt2/tests/`](../pt2/tests/) and [`pt2/frontend/tests/`](../pt2/frontend/tests/) |

## Deployment and testing

The host provides Docker Engine, Compose, and a browser. Node.js builds the frontend. Python serves the compiled assets and API. The separate checks image runs unit tests, TypeScript checking, and Playwright against the built application. The CI workflow runs the same command as a local checkout.

The [justfile](../justfile) wraps the common compose commands as `just` recipes (`just build`, `just run`, `just stop`, `just checks`, and more); see the [run and check commands](../README.md#first-run) for the raw commands and the [stack and deployment decision](decisions/0001-docker-packaged-web-app.md).

## Workflow and remaining decisions

PhotoSync delivers Android photos and videos to LAN SMB storage. The reviewer selects a fixed range in Day Grid, edits in Large preview, then pauses, aborts, or confirms publication. Later arrivals stay in the inbox for a separate pass. Yearly copies can have a new filesystem Created time. The laptop pilot verified publication of a disposable JPEG and MP4. [Review workflow plan](local-photo-triage-plan.md)
