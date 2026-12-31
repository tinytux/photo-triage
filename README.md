# Photo Triage

Photo Triage is a local web app for reviewing a photo archive before it lands in your permanent collection.
After [PhotoSync](https://www.photosync-app.com) (or any transfer) drops new photos and videos into your input folders,
Photo Triage scans them, shows them in a chronological **Day Grid**, and lets you reject, rate, and publish them
into yearly archive folders — all from the browser, with keyboard shortcuts.

## How it works

```mermaid
flowchart TD
    Phone["Phone uploads<br/>(read-only)"] --> Scanner
    Received["Received files<br/>(read-only)"] --> Scanner
    Scanner["Scanner<br/>(ExifTool + FFmpeg)"] --> Inbox["Inbox<br/>Day Grid"]
    Inbox --> Review["Review<br/>Contact sheet + preview overlay"]
    Inbox --> Duplicates["Duplicates"]
    Duplicates --> Review
    Review -->|"Finish and publish"| Archive["Yearly archive<br/>+ XMP sidecars"]
    Archive <-->|"Trash / Restore"| Trash["Trash"]
    Review -.->|"Pause / Abort"| Inbox
```

1. **Scan** — The app recursively scans your two input folders (phone uploads and received files) read-only. New files are staged locally, verified by SHA-256, and shown in the Day Grid grouped by capture day. Already-published or rejected files are skipped even under a new name.
2. **Review** — Select a day (or a range of days) to start a review on the **Contact sheet**. You mark rejections, set 1–5 stars, and toggle favorites directly on the tiles; **Enter** opens a large preview overlay for single items or side-by-side comparison, **Esc** closes it. Every edit saves immediately to a local draft, so pausing, closing the app, or restarting never loses work. Untouched items count as keepers.
3. **Publish** — **Finish and publish** shows a summary dialog (the sheet already shows every Keep/Reject state). Keepers are copied (with verified original bytes, original Modified time, and an adjacent `.xmp` sidecar) into their capture-year folder. Rejections are recorded by content hash and never reappear.
4. **Browse** — **Accepted years** lets you browse published media by year, edit stars/favorites, and move items to trash (with restore).

### Feature guides

| Feature            | What it does                                                          | Deep dive                                                                   |
|--------------------|-----------------------------------------------------------------------|-----------------------------------------------------------------------------|
| Day Grid           | Pending items grouped by capture day; click a tile to save your place | [Workflow plan](docs/local-photo-triage-plan.md)                            |
| Contact sheet      | Review a range on a tile grid; Enter opens the preview overlay        | [Decision 0004](docs/decisions/0004-contact-sheet-idempotent-publish.md)    |
| Bursts             | Consecutive shots from one phone shown as an expandable strip         | [Burst rules](docs/day-grid-bursts.md)                                      |
| Pinned comparison  | Compare photos side by side in an overlay on the sheet                | [Decision 0004](docs/decisions/0004-contact-sheet-idempotent-publish.md)    |
| Undated items      | Assign an archive year to files without a capture date                | [Workflow plan](docs/local-photo-triage-plan.md)                            |
| Duplicates         | Find resized/recompressed copies by perceptual hash                   | [Matching rules](docs/day-grid-duplicates.md)                               |
| Accepted years     | Browse published media, edit metadata, trash/restore                  | [Workflow plan](docs/local-photo-triage-plan.md#manage-accepted-years)      |
| Keyboard shortcuts | ←/→ navigate, Space favorite, 1–5 stars, 0 clear, Del reject, Enter preview, Esc close | [Workflow plan](docs/local-photo-triage-plan.md)             |

## First run

For a first run with empty inputs and a persistent Docker volume, run these commands from the repository root:

```sh
docker compose -f pt2/compose.yaml up --build --wait
docker compose -f pt2/compose.yaml run --build --rm checks
```

With [just](https://just.systems) installed, the [justfile](justfile) wraps these as `just build && just run` and `just checks`.

Open [localhost:8082](http://127.0.0.1:8082/). Set `PT2_PORT` to choose another host port.

## Configuration

To use your own folders, create a local `pt2/.env` with absolute host paths:

```dotenv
PT2_PHONE_DIR=/mnt/phone-uploads
PT2_RECEIVED_DIR=/home/example/Pictures/received
PT2_DATA_DIR=/home/example/Pictures/triage-inbox
PT2_ARCHIVE_DIR=/home/example/Pictures/years
PT2_USER=1000:1000
PT2_TIMEZONE=UTC
```

Create the state folder (`PT2_DATA_DIR`) first. Use the numeric user and group from `id -u` and `id -g`. That user needs read access to the inputs and write access to the state directory. Keep the state directory separate from both inputs and the yearly archive. The two inputs are mounted read-only; you can omit either to use an empty folder.

For phones that omit a camera serial, map their dedicated PhotoSync directories to labels using container paths:

```dotenv
PT2_DEVICE_FOLDERS='{\"/sources/phone/phone-a\":\"Phone A\",\"/sources/phone/phone-b\":\"Phone B\"}'
```

See the [burst grouping rules](docs/day-grid-bursts.md) for details. For a removable or intermittent share, bind a stable parent and set `PT2_SOURCES` with the share's relative path; see the [architecture overview](docs/architecture.md) for the full list of environment variables.

## Operations

With [just](https://just.systems) installed, the [justfile](justfile) at the repository root provides these shortcuts:

| Recipe          | Command                                                                    |
|-----------------|----------------------------------------------------------------------------|
| `just build`    | Build the app image                                                         |
| `just run`      | Start without rebuilding and print the browser URL                          |
| `just stop`     | Stop and remove containers                                                  |
| `just recreate` | Recreate after a host remount that is invisible inside the container       |
| `just logs`     | Follow the app logs                                                         |
| `just checks`   | Run the container checks (same as CI)                                       |
| `just test ...` | Run a custom command in the checks container                                |
| `just health`   | Curl the health endpoint on `PT2_PORT` (default 8082)                       |

The raw compose commands they wrap:

```sh
# Start after configuration changes
docker compose -f pt2/compose.yaml up --build --wait

# Offline start (no rebuild)
docker compose -f pt2/compose.yaml up --no-build --pull never --wait

# Stop
docker compose -f pt2/compose.yaml down

# Recreate after a host remount that is invisible inside the container
docker compose -f pt2/compose.yaml up -d --force-recreate app
```

The app, ExifTool, and FFmpeg all run inside Docker. See the [architecture and state layout](docs/architecture.md) for how the pieces fit together.

## Documentation

| Document                                                | Contents                                                        |
|---------------------------------------------------------|-----------------------------------------------------------------|
| [Architecture overview](docs/architecture.md)           | Components, state layout, publication, trash, deployment        |
| [Review workflow plan](docs/local-photo-triage-plan.md) | Accepted requirements, session lifecycle, implementation status |
| [Burst grouping](docs/day-grid-bursts.md)               | Burst detection rules and configuration                         |
| [Duplicates matching](docs/day-grid-duplicates.md)      | Perceptual hash rules and configuration                         |
| [Decision records](docs/decisions/)                     | Stack, cutover, and hash decisions                              |
