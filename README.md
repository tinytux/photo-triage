# Photo Triage

Review a photo archive one year at a time in [Immich](https://immich.app/), either on your laptop or on a Proxmox worker shared with people on your LAN. Your published archive and synchronization history stay on the laptop or an attached drive.

## Photo Triage v2

The v2 app opens a local Day Grid of pending photos and videos. After PhotoSync finishes, start the app to scan both inputs recursively. Click a tile to save your place. Use **Scan again** after another transfer while the app is running.

Select a day heading to review that day. Select a second heading to include the days between them, then choose **Start review** with the displayed item count. In **Large preview**, navigate with the filmstrip or **Previous** and **Next**. Mark or undo a rejection, set or clear stars, and toggle a favorite. Every edit saves immediately in the local review draft. Untouched items count as keepers. **Pause review** and **Resume review** let you switch views. A restart restores your last view and selection. Later arrivals appear in the inbox and can be reviewed in a later session. **Abort review** discards all edits in this review, including changes made before a pause. All items remain pending. **Finish and publish** shows the reviewed photos and videos in capture order, with a Keep or Reject label on every thumbnail. Check the counts and destination in the publication summary before confirming. Keepers get a verified original and an adjacent `.xmp` file in their capture-year folder. The app records completed keepers and rejections by content hash in local JSON. A later scan skips both, even under a new filename or after you manually remove a yearly copy. Choose **Resume publication** to retry a confirmed review after an interruption.

Day Grid shows consecutive shots from one phone in an expanded **Burst** strip when three or more photos fall within ten seconds and adjacent shots are at most two seconds apart. Select the photo to pin and choose **Compare N photos** to review just that burst. Selecting the day heading still includes all items on the day.

In a review with two or more photos, choose **Pin as reference** to keep the current photo on the left. Use the filmstrip or arrow keys to compare other photos on the right. Stars, favorites, and **Del** act on the right-hand candidate. Choose **Pin this candidate** to make it the new reference, or **Close comparison** to return to single-item review. A paused review remembers both photos.

For files without a capture date, choose **Review undated items** in Day Grid. Enter an **Archive year** for each keeper and choose **Assign year**. Rejected items need no year. Publication copies each keeper to its assigned year folder and preserves its original Modified time.

Choose **Accepted years** to browse published photos and videos. The current year opens first. Select a year cover to see its grid, then a thumbnail for a larger preview or video playback. In an open album preview, stars and favorites save immediately to the local XMP sidecar. **Refresh** picks up changes made in the year folders. Older folders work even if they predate v2.

In an accepted item’s preview, press **Del** or choose **Move to trash**, then confirm its year and filename. **Trash → Restore** returns the media and its XMP to that year. If its name is occupied, the restored copy gets a hash suffix. Source folders stay untouched. A later scan skips renamed copies with identical bytes and accepts changed versions into the inbox. After an interruption, open **Trash** to resume the move or restore. **Empty trash** shows how many items will be permanently removed. Confirm to delete their stored media and sidecars. Future scans still skip identical files.

In **Large preview** and an open **Accepted years** preview, press **← / →** for the previous or next item, **Space** to toggle favorite, **1–5** to set stars, and **0** to clear stars. In **Large preview**, **Del** marks the selected item for rejection and advances to the next item. On the last item it stays in place. Pressing **Del** on a marked item clears the rejection and keeps that item selected. The first and last items are the navigation boundaries. Focused input fields, rating menus, and video controls retain their normal keyboard actions.

For a first run with empty inputs and a persistent Docker volume, run these commands from the repository root:

```sh
docker compose -f pt2/compose.yaml up --build --wait
docker compose -f pt2/compose.yaml run --build --rm checks
```

Open [localhost:8082](http://127.0.0.1:8082/). Set `PT2_PORT` to choose another host port.

To use your own folders, create a local `pt2/.env` with absolute host paths. For example:

```dotenv
PT2_PHONE_DIR=/mnt/phone-uploads
PT2_RECEIVED_DIR=/home/example/Pictures/received
PT2_DATA_DIR=/home/example/Pictures/triage-inbox
PT2_ARCHIVE_DIR=/home/example/Pictures/years
PT2_USER=1000:1000
PT2_TIMEZONE=UTC
```

Create the state folder first. Use the numeric user and group from `id -u` and `id -g`. That user needs read access to the inputs and write access to the state directory. Keep the state directory separate from both inputs and the yearly keep folders. Keep using the same state directory across runs. The two inputs are mounted read-only. You can omit either input to use an empty folder for it.

For phones that omit a camera serial, identify their dedicated PhotoSync directories in `pt2/.env`. Use paths **inside the container**, for example:

```dotenv
PT2_DEVICE_FOLDERS='{"/sources/phone/phone-a":"Phone A","/sources/phone/phone-b":"Phone B"}'
```

If the entire phone mount belongs to one device, you can map `/sources/phone` itself. Leave shared directories unmapped. The strip also requires an embedded original capture time with seconds precision. [Grouping rules](docs/day-grid-bursts.md)

The **Duplicates** navigation entry lists pending photos whose perceptual hash (imagehash pHash, 64 bits) matches another pending photo or a published/rejected history receipt within a Hamming distance of `PT2_DUPLICATE_HAMMING_MAX` (default `10`, i.e. 10/64). Each row shows the reference on the left and the first pending copy with a "+N more" badge; **Compare** opens a fixed review of all pending copies. A match is only a suggestion — nothing is auto-rejected. [Matching rules](docs/day-grid-duplicates.md)

Set `PT2_ARCHIVE_DIR` to a separate, existing, writable directory when you want to publish. The app sets and verifies each keeper’s filesystem Modified time against the original input, down to the nanosecond. The yearly copy can have a new Created time. If the destination rounds the Modified time, the pre-publication check leaves the draft editable.

The configured bind directories must exist for Docker to start. For a removable or intermittent share, bind a stable parent to `PT2_PHONE_DIR` and set `PT2_SOURCES='["/sources/phone/uploads", "/sources/received"]'` in `pt2/.env`, substituting the share’s relative path for `uploads`. The scanner reports an inaccessible input and the grid still opens staged media. An unmounted share that presents an empty directory scans as empty. If a host remount is invisible inside a running container, recreate the app after reconnecting with `docker compose -f pt2/compose.yaml up -d --force-recreate app`.

Use `docker compose -f pt2/compose.yaml up --build --wait` after configuration changes. Subsequent offline starts can use `docker compose -f pt2/compose.yaml up --no-build --pull never --wait`. Stop v2 with `docker compose -f pt2/compose.yaml down`. The app, ExifTool, and FFmpeg run inside Docker.

See the [v2 architecture and state layout](docs/architecture.md). The rest of this README describes the existing Immich-based application.

## What you can do

- **Review photos:** Start or resume a local or remote review, invite LAN participants to a remote review, synchronize decisions and new photos, and pause the review.
- **Publish and recover:** Finish a review, publish changes and rejected photos, compare checkpoints, restore files, and resolve conflicts.
- **Manage the installation:** Inspect the review, use advanced maintenance tools, or recreate a remote worker from published years.

Keep an independent backup of the archive and synchronization state. Immich can modify photo metadata and its Trash contains originals that have not yet been published.

## Installation

Use GNU/Linux with Python 3.11 or newer, Docker Engine and the Docker Compose plugin, rsync and ExifTool. Remote reviews also need SSH access to Proxmox and a configured worker. The first start downloads Immich images and models; keep those available for offline laptop use. The default Immich image version is `v3.3.5`.

Run the guide from this directory:

```sh
./photo-triage
```

If no managed profile is configured, choose an existing archive directory containing year directories, such as `2026/`. For phone sources or a remote worker, configure the profile described in [Phone sources and synchronization](docs/phone-sync.md). The guide remembers each active year's location.

## Review and synchronization

1. Choose **Review photos → Start/Resume**, select a year and choose **Local laptop** or **Remote Proxmox**. Local Immich listens on loopback; remote Immich listens on the LAN. A remote review continues after the laptop or its SSH connection disconnects.
2. Log in to the year’s Immich instance. New databases use `admin@local` / `admin` unless configured otherwise. Rate, tag, favorite, and move unwanted photos to Trash. Participants must not empty Trash or permanently delete assets.
3. To synchronize an active review, ask participants to stop editing briefly, then choose **Sync changes and new photos**. Photo Triage captures decisions, pauses Immich for a stable filesystem, publishes the results, imports new source photos, requests a scan, and restarts the review. Trashed originals remain in Immich Trash while their archive copies are stored under `.deleted/`; restoring an item in Immich is reflected by the next sync. Unavailable sources are reported and are not treated as deletions.
4. Choose **Pause** to stop the review without publishing its final state. Choose **Publish and recover → Finish and publish** to save the final decisions and stop the year. Finish successfully before moving that year to the other location. A verified fresh working copy is staged at the destination and older data is retained for recovery.

If a sync is interrupted, reconnect and choose Sync again. A durable journal protects incomplete work; a conflict or failed verification stops the operation for review. Do not delete transaction files or overwrite either copy while resolving a problem.

## Commands and settings

```sh
./photo-triage guide
./photo-triage start 2026 --location local --open
./photo-triage start 2026 --location remote --open
./photo-triage status 2026
./photo-triage stop 2026
./photo-triage finish 2026 --yes
./photo-triage finish 2026 --yes --cleanup
```

Sync, checkpoints, comparisons, restore, source assignment, conflict resolution, and worker management are available in the guide. `--cleanup` removes temporary stack data after successful publication.

Private settings are read from `.photo-triage.toml` in the application directory. Protect it with `chmod 600 .photo-triage.toml`; it is ignored by Git. For example:

```toml
sync_config = ".photo-triage-sync.json"
exiftool = "/usr/bin/exiftool"
admin_email = "admin@local"
admin_password = "admin"
```

The corresponding `PHOTO_TRIAGE_*` environment variables may also be used; TOML settings take precedence. If you change an Immich password in its GUI, update the private settings on the machine running that year as well. All participants using the shared account have its privileges; restrict LAN access appropriately.

See [Phone sources and synchronization](docs/phone-sync.md) and [Proxmox setup](docs/pve-setup.md) for the profile, recovery, and deployment details.

## Development

```sh
python3 -B -m unittest discover -s tests -v
```

The optional synthetic Docker smoke test uses disposable photos and isolated containers: `python3 -B tests/smoke_python_runtime.py`. It requires Docker, the pinned images and sufficient resources.
