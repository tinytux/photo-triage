# Photo Triage

Review a photo archive one year at a time in [Immich](https://immich.app/), either on your laptop or on a Proxmox worker shared with people on your LAN. Your published archive and synchronization history stay on the laptop or an attached drive.

## Photo Triage v2

The dedicated web app foundation is in `pt2/`. With Docker Engine and Docker Compose installed, run these commands from the repository root.

```sh
docker compose -f pt2/compose.yaml up --build --wait
docker compose -f pt2/compose.yaml run --build --rm checks
```

Open [localhost:8082](http://127.0.0.1:8082/) for the starter page. Set `PT2_PORT` before starting if you need another host port. The first build downloads the locked dependencies. For later offline starts with the local image already built, use `docker compose -f pt2/compose.yaml up --no-build --pull never --wait`. Stop v2 with `docker compose -f pt2/compose.yaml down`.

See the [v2 architecture overview](docs/architecture.md). The rest of this README describes the existing Immich-based application.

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
