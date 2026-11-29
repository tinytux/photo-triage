# Photo Triage v2 architecture

The laptop hosts one Compose project for v2. FastAPI serves the React Day Grid, Large preview, and inbox API from the same loopback address. One background thread scans on startup or when the reviewer clicks **Scan again**. The reviewer can browse staged items while the scan runs.

```mermaid
flowchart LR
    Input["Read-only input folders"] --> Scanner["Scanner, ExifTool and FFmpeg"]
    Scanner --> Data["Local state directory"]
    Browser["Day Grid and Large preview"] --> API["FastAPI"]
    API --> Data
    API --> Scanner
```

## Inbox state and recovery

- `app/inbox.py` reads regular media files recursively, skips symlinks and identifies identical bytes by SHA-256. For a new item it copies and verifies the original, records source paths and timestamps, and renames its completed staging directory into `/data/items/<sha256>/`. Duplicate content under a new path adds a source reference. Source removal has no effect on staged items.
- Each item directory contains `original.<extension>`, `item.json`, and a small `preview.jpg` when decoding succeeds. The JSON records the first source’s modification time in nanoseconds and the creation time exposed by the input mount, or null if unavailable. Capture dates used for display are separate from these filesystem timestamps.
- `app/media.py` reads capture metadata with ExifTool, then tries a dated camera or messaging filename. Items without a usable capture date appear under **Undated**. Embedded camera-local times retain their wall-clock date. QuickTime UTC timestamps use the configured timezone (default UTC). FFmpeg generates a JPEG thumbnail for photos and a frame for videos. An unavailable preview leaves the item visible and selectable.
- `selection.json` stores the selected content hash. Restart loads the item records and selection, discards unfinished copies in `.pt2-staging/`, and scans again. The app uses atomic JSON replacement and an exclusive writer lock on the state directory. Keep this directory on a local filesystem that supports file locking and atomic rename.
- `review.json` holds one active review. It records the inclusive dates, ordered content hashes, selected hash, last view (inbox or review), and draft decisions. The `decisions` object maps an item hash to changed `rating` (0–5, with 0 for unrated), `favorite`, and/or `rejected` fields. A missing field inherits the item metadata or the default of unrated, unfavorited, and kept. Older reviews with no decisions field open with an empty draft. Starting a review checks the displayed count and snapshots the range under the scanner’s state lock. Since scans only add items, a changed count triggers a fresh preview. Each decision, position, or view change atomically replaces the file. Aborting a review writes JSON null and releases the range.
- `GET /api/inbox` lists items in capture order and returns the saved review. `POST /api/reviews` starts the range. View changes, tile selections and aborting the session use its review ID so a stale tab cannot modify a later session.
- `GET /api/scan` reports progress and read errors. `POST /api/scan` starts a scan or returns progress for the active scan. The per-item preview and selection endpoints use the content hash. Day Grid serves JPEG thumbnails.
- Large preview lives in `pt2/frontend/src/LargePreview.tsx`. `PATCH /api/reviews/{review_id}/items/{digest}` sets one explicit decision on an item in the open review. The server merges it with the existing draft under the writer lock, so retrying a change is safe. The UI acknowledges the change after the write succeeds.
- The review-scoped media endpoint serves an on-demand JPEG up to 2048 pixels on each side or a seekable video from the staged original. If the browser cannot play that video, it requests a local WebM conversion. FFmpeg caches completed renditions beside the staged original. Failed decodes leave the thumbnail and review controls available.

## Where to change what

| Area | Location |
| --- | --- |
| API and serving the frontend | [`pt2/app/`](../pt2/app/) |
| Browser UI, TypeScript, and Vite | [`pt2/frontend/`](../pt2/frontend/) |
| Build stages, runtime, and test container | [Dockerfile](../pt2/Dockerfile) and [Compose configuration](../pt2/compose.yaml) |
| API and browser tests | [`pt2/tests/`](../pt2/tests/) and [`pt2/frontend/tests/`](../pt2/frontend/tests/) |

## Deployment and testing

The host provides Docker Engine, Compose, and a browser. Node.js builds the frontend. Python serves the compiled assets and API. The separate checks image runs unit tests, TypeScript checking, and Playwright against the built application. The v2 CI workflow runs the same command as a local checkout.

See the [run and check commands](../README.md#photo-triage-v2) and the [stack and deployment decision](decisions/0001-docker-packaged-web-app.md).

## Planned workflow

PhotoSync delivers Android photos and videos to LAN SMB storage. The Day Grid inbox, resumable range reviews, and Large preview with draft decisions are implemented. The reviewer picks one or two day headings and confirms the inclusive range. Later arrivals stay in the inbox for another pass. Finish and publish is the next milestone. [Review workflow plan](local-photo-triage-plan.md)

The app keeps rating, favorite, and rejection edits in the active review draft across pauses and restarts. Aborting discards the draft. The planned publication step commits it and initiates removal of rejected triage copies after journaling the rejected hashes. Rejection applies to inbox items only. Publication history persists independently of the yearly folder so manual deletions are respected on later scans. Publishing must preserve the original input file’s Modified and Created timestamps. Created-time support needs verification on the intended storage.

The default inbox layout is Day Grid, a full-width chronological grid grouped by capture day. Large preview is the chosen screen for making review decisions within a saved range. Keyboard interactions, the publish experience, and migration from the Immich workflow remain open. Proxmox is a later deployment option. LAN access and delivery of the yearly folders back to the laptop will need their own design.
