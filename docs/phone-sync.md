# Managed phone imports and publication

The workstation coordinates two read-only sources, one published archive, and
independent working copies in Proxmox LXC 102. Immich only sees the working year.
Both phones feed the same year folders and the same rejection history.

## Setup

Install Python 3.11 or newer and ExifTool on the workstation (`python3` and
`libimage-exiftool-perl` on Debian/Ubuntu), plus the normal photo-triage utilities.
The worker needs Python 3.11+ and the normal photo-triage/Docker dependencies; it
does not need ExifTool. Deploy the same launcher, `lib/` and Compose file to
`/opt/photo-tirage` in LXC 102, retaining its private configuration and runtime data.
An unprivileged ExifTool installation is also supported: set
`PHOTO_TRIAGE_EXIFTOOL` in `.photo-triage.conf` to its executable's absolute path.

Verify normal, noninteractive SSH authentication with `ssh user@server`. The
coordinator uses the normal SSH configuration and `BatchMode=yes`; it does not
read password files or install SSH credentials. Additional SSH arguments can be
provided in the profile's `remote.ssh_options` array.

Copy [the example profile](phone-sync.example.json) to a private JSON file, such
as `.photo-triage-sync.json` in the repository. It names both phone folders:

- `user1`: `/srv/photos/photosync/user1/phone1`
- `user2`: `/srv/photos/photosync/user2/phone2`

It publishes to `/srv/media/sync`, stores durable coordination state separately
under `/srv/media/photo-tirage/source-sync`, and uses `/srv/photos` in LXC 102.
The source folders need read access; the archive and state roots need write access.
Roots must be separate, and source paths must not contain symlinks. Source IDs
are permanent: a different source root needs a new ID.

Add this setting to the workstation's existing private `.photo-triage.conf`:

```sh
PHOTO_TRIAGE_SYNC_CONFIG="$TOOL_DIR/.photo-triage-sync.json"
```

Do not enable the coordinator profile on the worker. Its launcher is invoked by
the coordinator through `ssh` → `pct exec` → `runuser`, as the `photo-tirage` user.
Omitting the profile preserves the original local workflow. For a working copy
on the same machine, omit `remote` and set a separate `working_root` instead.

## Replacing the worker

Before destroying an existing worker, finish each managed year and confirm its
publication succeeded. Keep the published archive, `.photo-triage-sync.json`,
`.photo-triage.conf`, and the entire `state_root` on the workstation. They hold
both the photos and the rejection history. Database-only Immich settings and
worker checkpoints need a separate backup if they must be retained.

In the guide, select **Manage the installation → Recreate remote worker** and
choose the published years to restore. The container ID must be free; this action
never destroys an existing container. It creates the worker using the profile's
existing host, container ID, service account, and paths, then verifies the
complete restored years including `.deleted/` and XMP sidecars. It leaves year
stacks stopped. A failed setup leaves the new container for inspection; remove it
separately before retrying. Immich excludes `.deleted/` from its library. The
existing sync state prevents rejected phone originals from being imported again.

Do not start a managed sync with an empty replacement year. The coordinator
refuses to interpret a previously populated working year with no known active or
recently rejected photos as deletions. Run `./photo-triage.sh import 2026 --dry-run`
after restoring the files, resolve any reported differences, and then start from
the workstation.
A fresh Immich database uses `admin@local` / `admin` unless configured otherwise;
if its password changes in the GUI, update the worker's private configuration to
match.

## Normal operation

```sh
./photo-triage.sh                   # managed guide, including source-discovered years
./photo-triage.sh start 2026 --open # reconcile, import, scan, open Immich
./photo-triage.sh stop 2026         # pause; do not publish
./photo-triage.sh finish 2026 --yes # export, preserve rejects, publish, finish
```

Start reuses an already running session. To add new phone media while a year is
running, use:

```sh
./photo-triage.sh add 2026 --dry-run  # preview without modifying state
./photo-triage.sh add 2026            # copy additions and request an Immich scan
```

`add` leaves pending Immich Trash in place. It hashes new or changed phone files,
compares hashes against the durable catalog, and lists destination names without
rehashing the existing archive or working collections. Files with the same name
but different content receive a hash suffix. A full managed import must have
established the catalog first. If an unfamiliar media path appears in the archive
or working collections, `add` refuses to proceed; pause and run a full managed
import to reconcile it. The fast path does not detect changed content at an
already indexed path; use full reconciliation for external edits or moves.
An unknown still/video companion of an already known source file is deferred to
full reconciliation because its primary may be in Immich Trash. Pending changes
in Immich are not exported by `add`. If interrupted, retry the same command;
the addition journal and staged files are retained until the scan is requested.
Adding is limited to a running year. To perform a full import instead, pause it
first. Finish briefly starts a paused database when necessary to export
its latest metadata. Reopening after Pause preserves those decisions, including
pending Trash. Normal Delete/Trash is supported; do not use Empty Trash or Delete
permanently. Closing the browser does not finish the session.

Finish keeps the database by default. Add `--cleanup` to remove it only after
successful publication. Years with a managed marker refuse direct worker-side
Start/Finish/Destroy/Restore commands; operate them from the workstation so file
and database state remain coordinated. Read-only inspection and pausing remain
available directly on the worker.

```sh
./photo-triage.sh import 2026 --dry-run
./photo-triage.sh import 2026
./photo-triage.sh publish 2026 --dry-run
./photo-triage.sh publish 2026
./photo-triage.sh unresolved           # JSON lines from the most recent source scan
./photo-triage.sh assign-year 2026 --source user2 --path 'Pictures/undated.jpg'
```

Dry runs do not change files, the database, or coordination state. They do not
export pending database edits, so their preview can differ from the actual
operation. `publish` performs the same reconciliation/publication as Finish;
it never imports newly discovered phone media. Manual year assignments apply to
that source file's current content and do not relocate already adopted media.
The `unresolved` command is read-only and can run while another managed operation
is in progress. Its output reflects the most recent source scan, so files added or
removed later appear after the next scan. It also applies the current filename-date
rules to cached results, so newly recognized dates disappear from the list.

Supported source media is discovered recursively. Capture dates take priority
over recognizable camera/messaging filename dates. Missing dates are reported
for manual assignment; filesystem timestamps are never used as a year fallback.
Filename detection accepts valid `YYYYMMDD` and older `YYYYDDMM` date components,
including Threema names with time and millisecond suffixes. It uses only the year
for routing and does not alter the media's capture-time metadata.
As a further fallback it recognizes Unix-millisecond timestamps in numeric Camera
JPEG names, numeric Threema GIF names, and `VivaCut_video_<timestamp>_HD.mp4`
names. The profile's `timestamp_timezone` controls the year at timezone boundaries;
it defaults to `UTC`, and the example profile uses `UTC`. These timestamps
may indicate when a file was saved, received or exported rather than when it was
captured. Existing embedded capture dates and manual assignments still take priority.
Existing archive year assignments take precedence. Non-media source files are
ignored except associated XMP sidecars; existing archive files are retained.

## Identity, metadata and conflicts

SHA-256 identifies exact file contents across both phones and all archive years.
The first scan reads the originals and extracts dates. Later scans reuse cached
hashes when the source path, device, inode, size, modification time and change
time are unchanged; only new or changed source media are read again. The cache
is `source-cache.json` under `state_root` and is saved on successful imports.
Dry runs do not save it. File metadata is not proof that content is unchanged;
use `./photo-triage.sh import 2026 --verify-source-hashes` while the year is
paused to reread all source media. This source cache does not speed up the
separate full archive and worker inventories, and normal imports still preserve
pending Immich Trash into `.deleted/` before reconciliation.
Renaming or deleting a
phone file does not change the curated collection. Changed content becomes a new
candidate; visually similar files are not treated as duplicates.

Identical source media is imported once with both source associations recorded.
Different content with an occupied filename receives a deterministic hash suffix.
New files use the existing flat yearly layout. Matching still/video companions
share a collision suffix. Existing duplicate archive files are preserved.

The index survives stack cleanup and manual removal of `.deleted/` files. A
rejected photo discovered later on the other phone therefore remains rejected.
Unavailable sources are reported as incomplete scans; available sources continue,
and previous decisions are never discarded.

Stars, tags and hearts are metadata, not inclusion criteria: everything not
trashed is kept. Both XMP naming conventions are supported. Source sidecars never
replace reviewed sidecars. Conflicting sidecars on new duplicate originals are
reported. External XMP edits refresh existing Immich assets, including removing
tags, ratings and Favorite hearts.

The coordinator compares both collections with their previous inventories.
One-sided additions, edits, and moves within a year carry across. Direct removal
of a previously published original counts as rejection; its retained working copy
and companions move into `.deleted/`. Removing an already rejected published
file does not reimport it. Avoid editing files while synchronization runs.
An entire missing archive root or previously populated year folder is treated as
unavailable, not as a batch of photo deletions. Restore the folder or mount first.

Conflicting changes stop that year's synchronization and preserve both copies.
The guide offers a version choice, or use the conflict ID printed by the command:

```sh
./photo-triage.sh resolve 2026 --asset <conflict-id> --prefer archive
# or --prefer working
./photo-triage.sh import 2026
```

A choice applies only to the exact versions shown. If either changes again, the
conflict is reconsidered. Path collisions, malformed XMP and ambiguous companion
metadata require correcting the named files before retrying. Initial adoption
also reports disagreements between existing collections instead of overwriting them.

## Recovery and storage

The workstation serializes managed operations, and the worker holds the existing
year lock throughout each operation. Copies are staged and checksum-verified.
Replacements/removals have independent recovery copies; new destinations are
published before obsolete paths are removed. No originals share an inode with
sources or checkpoints.

The profile's `state_root` retains `state.json` (identities, source associations,
year baselines and assignments), source-date cache, conflict choices, and
`<year>.pending.json` and `<year>.add.pending.json` transaction journals. `archive/<year>/` contains staged
blobs, per-file progress receipts, and checkpoints of replaced/removed files.
Equivalent worker checkpoints and receipts live under
`snapshots/<year>/.sync-files/`; pending metadata and managed markers are alongside
them. This state is deliberately outside `stacks/` and survives database cleanup.

On interruption, retry the same import or Finish. The journal resumes the existing
transaction, reuses verified files already transferred to the worker, verifies
completed files, and refuses to overwrite unexpected edits.
Finish is not marked successful, and cleanup is not performed, until publication
succeeds. Keep pending journals, blobs and checkpoints intact. Source sync state
and working copies consume additional disk space; checkpoint retention is manual.

## Tests

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tests/smoke_source_sync.py --proxmox user@server --container 102
```

The opt-in live test uses synthetic images, two temporary phone folders, an
isolated working/archive/state tree, and year/port **9877**. It refuses to reuse an
existing project for that year, disables model downloads for its test instance,
and removes its own containers and temporary data afterward. It exercises actual
Immich Trash, XMP import/export, external favorite/rating/tag changes, subsequent
imports, publication, and cleanup, checking that source contents remain unchanged.
