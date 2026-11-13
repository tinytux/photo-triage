# photo-triage

Review your local photo archive one year at a time using a disposable
[Immich](https://github.com/immich-app/immich) instance. Keep your existing folders
and filenames, rate and tag photos, and recover selected files from local checkpoints.

## What you can do

- **Review photos:** Import a year, review and organize photos, add phone photos,
  and pause or resume your work.
- **Publish and recover:** Finish a review, preserve deleted items, publish changes,
  compare checkpoints, restore files, and resolve synchronization conflicts.
- **Manage the installation:** Inspect and stop year stacks, access advanced tools,
  and recreate a managed remote worker from the archive and sync state.

**Immich has write access to the selected year's original files. Deleting assets
can delete originals; metadata edits can write `.xmp` sidecars. Keep an independent,
offline backup before using this tool.** Checkpoints are useful for recovery, but
live on this machine and cannot protect you against disk failure.

## Installation

Use a GNU/Linux host with Bash 4.4 or newer, Docker Engine and the Docker Compose
plugin (`docker compose`), `rsync`, `flock` (util-linux), `jq`, and `curl`.
Standard GNU utilities, including `realpath` and `readlink`, are also required.
macOS, Windows, and the `docker-compose` command are not supported.
Python 3 and ShellCheck are needed only for development checks.

Clone or download this repository, then open its directory in a terminal. On
Debian/Ubuntu, install the host utilities with:

```sh
sudo apt-get install bash coreutils util-linux rsync jq curl
```

Install [Docker Engine and its Compose plugin](https://docs.docker.com/engine/install/)
and verify that your user can run both commands successfully:

```sh
docker info
docker compose version
```

The default Immich version is **v3.3.5**. Images and machine-learning models are
downloaded on first use, so allow time, network access, and disk space for them,
the Immich database and generated files, and a full first copy of the selected
year. The archive must contain four-digit year directories, for example:

```text
/path/to/photos/
  2023/
    holiday/IMG_0001.jpg
  2024/
    IMG_0002.jpg
```

No `.env` setup is required: `.env.template` is a reference, and the launcher
generates each year's configuration. From the repository directory, run:

```sh
./photo-triage.sh guide --root /path/to/photos
```

## Everyday workflow

For the two-phone workflow with Proxmox working copies, see
[Managed phone imports](docs/phone-sync.md). That optional mode reads both phone
folders without modifying them, imports new content on Start, and publishes the
curated year and `.deleted/` on Finish. It requires Python 3.11+, ExifTool, and SSH
in addition to the dependencies above. The default local workflow follows below.

Run `./photo-triage.sh` for the guide. On the first launch, choose the archive root
containing folders such as `2023/` and `2024/`. The root is remembered for later
launches. Choose **Review photos**, select a year, then:

1. **Start/Resume** saves a checkpoint, starts Immich, configures the library,
   waits for metadata import, restores hearts from `Favorite` tags, and opens your
   browser. Log in with **`admin@local` / `admin`** for the local defaults, or your
   configured credentials. The first checkpoint is a full
   copy and can take a while, as can the first metadata import.
2. Review, rate, tag, favorite, and use Immich's normal **Delete** action to put
   unwanted photos in **Trash**. Leave them there; Finish preserves their files
   in the year's `.deleted/` folder. Restore from Immich Trash to undo a selection
   before finishing.
   Thumbnail and other background processing can continue; the launcher shows scan
   activity and available photo/video counts when supported.
3. **Pause** stops the year while keeping its data. Start/Resume continues your work
   on another day. Starting a healthy, configured year that is already running
   simply reuses it without another checkpoint or scan.
4. Return to the main menu and choose **Publish and recover → Review changes**
   to see everything that changed since you began that year. Choose **This
   session** to compare with the latest checkpoint instead.
5. Under **Publish and recover**, choose **Finish year**. This saves hearts as
   `Favorite` XMP tags, waits for sidecar writes,
   collects the year's Trash, pauses Immich, and previews the files to preserve.
   After confirmation, it saves a checkpoint and moves those files into `.deleted/`,
   reviews the changes, and marks the year finished. Keep its temporary Immich
   data, or choose cleanup to reclaim that space. Archive files and checkpoints
   remain available.

You can reopen a finished year with Start/Resume. Its original checkpoint stays
the baseline. Multiple years can run in parallel, each with its own database,
containers, and port (`http://localhost:<year>`).

The year list shows **New**, **Running**, **Paused**, **Finished**, or **Unavailable**.
Unavailable means the archive or stack state could not be accessed; check the
archive mount, permissions, or Docker. Under **Manage the installation**, the advanced menu provides manual
checkpoints, checkpoint listing, rescanning, favorites synchronization, and server logs. Press Ctrl-C to stop
following logs, then relaunch the guide when needed.

Only the web interface is published to the host, bound to `127.0.0.1` by default.
The local defaults are `admin@local` / `admin`. For a trusted LAN deployment,
create a private `.photo-triage.conf` in the repository directory, with mode `600`:

```sh
PHOTO_TRIAGE_BIND_ADDRESS=0.0.0.0
PHOTO_TRIAGE_WEB_HOST=192.0.2.10
PHOTO_TRIAGE_ADMIN_EMAIL=admin@local
PHOTO_TRIAGE_ADMIN_PASSWORD=admin
```

This is trusted shell configuration, automatically loaded by the launcher and
ignored by Git. Set it before creating the first year; for an existing account,
its actual password must match the configured password. If you change it in the
Immich interface, update this file to match so the launcher can access the API.
Internal API calls continue to use localhost. All people using this account share
review decisions and administrative access. Restrict access to your trusted LAN;
the default password is publicly known.
See [the Proxmox deployment notes](docs/pve-setup.md) for this installation.

Containers never restart automatically after reboot,
a crash, or a Docker restart. Only starting the year brings them up. Use
`stop-all` to stop every saved year stack; its data remains available to start
again later.

## Explicit commands

Run `./photo-triage.sh --help` to list commands and options. Running
without arguments outside a terminal prints help; it never waits for input.

```sh
./photo-triage.sh guide [--root /path/to/archive]
./photo-triage.sh start 2023 [--root /path/to/archive] [--open]
./photo-triage.sh open 2023
./photo-triage.sh stop 2023
./photo-triage.sh stop-all                    # stop every saved year stack
./photo-triage.sh status 2023
./photo-triage.sh review 2023                 # all changes since the earliest checkpoint
./photo-triage.sh review 2023 --session       # changes since the latest checkpoint
./photo-triage.sh review 2023 <name>          # compare with a named checkpoint
./photo-triage.sh finish 2023                 # guided final review and optional cleanup
./photo-triage.sh finish 2023 --yes           # pause, review, finish; keep stack data
./photo-triage.sh finish 2023 --yes --cleanup # also remove the stack's temporary data
./photo-triage.sh rescan 2023
./photo-triage.sh sync-favorites 2023         # running year: save hearts as XMP tags
./photo-triage.sh snapshot 2023
./photo-triage.sh snapshots 2023
./photo-triage.sh logs 2023 immich-server
./photo-triage.sh down 2023                    # remove containers, keep their data
./photo-triage.sh destroy 2023 --yes           # remove containers and stack data
```

Without `--open`, explicit `start` prints the URL instead of opening a browser.
If browser launching fails, use the printed address. The login instructions are
always shown; browser authentication is handled by Immich.

The archive root for new years comes from `--root`, then `ARCHIVE_ROOT`, then the
remembered root, then `/srv/media/sync`. Existing years keep their saved folder
paths. A conflicting `--root` fails with instructions instead of changing an
existing year's archive. Relative roots are saved as absolute paths.

Startup checks tools, Docker, folder access, storage locations, and port conflicts
before configuration or checkpoint creation. A failed setup can be retried using
the same `start` command. If a partially configured session is still running, it
is paused before another checkpoint is taken. Per-year operation locks prevent
overlapping starts, restores, cleanup, and other modifying commands from this tool.

Server readiness is separate from import progress. A healthy server can still be
importing photos and generating thumbnails. If the pinned API does not expose
usable scan status, the tool reports **Import status unavailable**. An idle scan
queue never implies that all background work is finished.

Review compares files on disk. Items still in Immich's Trash, album membership,
and other database-only changes do not appear in that comparison until Finish
actually moves the files. Finish also lists the preserved Trash files separately.

### Deleted photos stay in `.deleted/`

Use Immich's normal **Delete → Trash** workflow. At **Finish year**, the launcher
moves trashed originals and their XMP sidecars into the same year's `.deleted/`
directory, preserving relative paths:

```text
2023/holiday/photo.jpg      → 2023/.deleted/holiday/photo.jpg
2023/holiday/photo.jpg.xmp  → 2023/.deleted/holiday/photo.jpg.xmp
```

Linked Live Photo videos are included. Both `photo.jpg.xmp` and `photo.xmp` sidecars
are preserved when present. A sidecar or linked video still needed by a kept asset
is copied, leaving its original available. Generated videos outside the archive
are disposable Immich data; the embedded original remains in its photo.

`.deleted/` is excluded from Immich scans, including after restarting or recreating
the stack. Existing custom library exclusions are preserved. The launcher never
purges `.deleted/`; delete its contents manually when you are ready. Checkpoints
include it, so deleting a file there does not remove retained checkpoint copies.

**Pause**, **stop-all**, and **down** do not move Trash files. Finishing a paused
year briefly starts its existing stack to export metadata and read Trash, then
stops it before moving files. Interactive Finish previews and confirms the moves;
`finish <year> --yes` confirms them without prompting. Avoid editing the archive
or continuing to use Immich while Finish runs.

Finish takes a checkpoint before the first move. Existing destinations are never
overwritten: resolve a reported collision manually, then retry. A persistent move
manifest records each file's checksum and progress. If a move fails or is interrupted,
the database is retained and the year stays unfinished. Retry `finish <year>` to
resume with Immich stopped; Start refuses while a move is unfinished. Do not remove
pending manifests or their recovery checkpoint. A missing Trash original without
a recorded successful move must be recovered before finishing.

Before Finish, Immich's Restore button works normally. After files move, restore
them from `.deleted/` to their original paths and rescan, or use the checkpoint
restore command. If the retained database still lists the asset in Trash, restore
its entry in Immich after returning the files. Retained Trash entries refer to the old paths and cannot
move files back from `.deleted/` for you.

Startup and resume verify that Trash is enabled with at least **36,500 days** of
retention. This is a long retention period, not an indefinite-retention setting.
Do not use **Empty Trash** or **Delete permanently** before Finish: those native
Immich actions can remove originals before the launcher preserves them. The launcher
never calls those actions. Direct `destroy` bypasses Trash preservation and favorites
export; prefer `finish --cleanup`. See Immich's
[deletion behavior](https://docs.immich.app/FAQ/).

### Favorites in XMP

The exact, top-level tag `Favorite` is reserved for the heart flag. At Start/Resume,
the launcher waits for library, metadata extraction, and sidecar jobs, then turns
on hearts for newly imported assets carrying that tag. Each asset is initialized
once per Immich database so an old tag cannot undo a later unfavorite action.

At Finish year, heart flags control the tag: favoriting adds `Favorite`, and
unfavoriting removes it. Immich writes the tags into XMP sidecars (normally
`003.jpg.xmp`), preserving other tags and star ratings. Cleanup can then discard
the database; importing those sidecars into a new year stack restores the hearts.
Use the heart control during review; changing the reserved tag on an already
initialized asset does not change its heart. Synchronization occurs at these
workflow steps, not continuously while browsing.

To save favorites before finishing, use `sync-favorites <year>` or the advanced
menu's **Sync favorites** action while the year is running. Pause retains hearts
in the database. Finishing a paused year briefly starts its existing stack to
export them, then stops it again. Direct `destroy` bypasses the export; use Finish
with cleanup to retain favorites in XMP.

Synchronization waits up to 1800 seconds; set `FAVORITE_SYNC_TIMEOUT` to a positive
number of seconds for larger imports. API errors, failed jobs, and timeouts abort
finishing before completion or cleanup. Retry failed jobs in Immich and run the
command again. No new host dependencies are needed.

### Review and checkpoints

`review` reports counts and filenames for deleted, modified, and added files.
It uses checksums to detect content changes, including edits that preserved file
size and timestamp. Large archives may take time to compare. Filenames are printed
with shell escaping so spaces, tabs, and newlines stay distinguishable.

The `diff` command compares against the latest checkpoint by default and uses
checksums to detect content changes:

```sh
./photo-triage.sh diff 2023
./photo-triage.sh diff 2023 --baseline
./photo-triage.sh diff 2023 <name>
```

The baseline is the **earliest retained checkpoint**. Removing that checkpoint changes the baseline. `destroy` does
not mark a year finished; use `finish` for the final review and completion state.

## Recover selected files

Pause the year first, then choose **Restore files** in the guide or run:

```sh
./photo-triage.sh stop 2023
./photo-triage.sh restore 2023
```

Choose a checkpoint, select numbered deleted or modified files, and review the
preview. Restoring modified files requires an explicit replacement choice.
The tool takes a checkpoint of the current archive before copying anything back.

For explicit paths, put paths relative to the year folder after `--`:

```sh
# Preview; asks for confirmation in a terminal, refuses to write outside one.
./photo-triage.sh restore 2023 -- 'holiday/day 1.jpg'

# Restore a missing file from the earliest retained checkpoint without prompting.
./photo-triage.sh restore 2023 --yes -- 'holiday/day 1.jpg'

# Explicitly replace an existing file from a named checkpoint.
./photo-triage.sh restore 2023 --snapshot 20261030-120000 --overwrite --yes -- 'holiday/day 1.jpg'
```

Noninteractive writes require `--yes`; existing files also require `--overwrite`.
Restores reject absolute paths, traversal, symlinks within selected file paths,
and non-regular files. Files are copied independently of their checkpoints. Each
file is published only after its temporary copy succeeds. If recovery fails or
is interrupted, earlier files
in the selection may already have been restored; the pre-restore checkpoint keeps
their previous contents available. Retry or recover from that checkpoint.

Review and restore also work after stack cleanup, using the retained archive path.
If the stack configuration still exists, Docker must be available so the tool can
verify that its containers are stopped. After restoring, start the year again,
or rescan it once running, to refresh Immich.

Checkpoints contain archive files, including sidecars. They do not restore the
Immich database, albums, jobs, or other state stored only inside Immich. Favorites
exported as `Favorite` XMP tags are included. Cleanup
removes that database and generated stack data. Finish keeps the stack data by
default; unattended cleanup requires both `--yes` and `--cleanup`.

## Storage and checkpoints

```text
photo-triage/
  .photo-triage.json                  remembered archive root
  stacks/<year>/.env                  generated per-year configuration
  stacks/<year>/.configured           successful setup marker
  stacks/<year>/.favorite-assets.json initialized hearts for this database
  stacks/<year>/upload/               generated Immich data
  stacks/<year>/pgdata/               PostgreSQL data
  snapshots/<year>/.workflow.json     archive path and completion state
  snapshots/<year>/.trash-moves/      persistent Trash move manifests
  snapshots/<year>/<timestamp>/       completed checkpoints
```

The first checkpoint is a full copy. Later checkpoints use `rsync --link-dest`
against the previous checkpoint; unchanged files share storage between
checkpoints when the snapshot filesystem supports hardlinks. The source archive
can be on a different filesystem. Changed and new files require additional space.
Content is checksummed before an older file is reused, so later checkpoints also
read the archive and previous checkpoint; large years can take time even when
little has changed. Keep checkpoints unmodified. Retention and pruning remain manual.

To keep runtime data on another disk, create `stacks` and/or `snapshots` as symlinks
to existing, writable directories before starting. Keep both storage locations
separate from the photo archive. Stop the year before a manual checkpoint if you
need a consistent view without concurrent Immich writes.

Checkpoints are serialized per year and published only when their copy completes.
Failed or interrupted copies are hidden from listing, review, and restoration.
Same-second checkpoints receive unique numeric suffixes. You can also recover
files manually by copying them from a completed checkpoint or your offline backup.

The machine-learning cache is shared between years in the Docker volume
`immich-ml-model-cache` and retained by cleanup. The Immich version is pinned in
each stack's `.env`; edit `IMMICH_VERSION` there to change a year's version.
Containers are Linux-oriented: Immich uses your host UID/GID, while PostgreSQL
manages its own database ownership. Cleanup can use the pinned database container
to reclaim its stopped, verified stack directory before removal.

## Troubleshooting

- **Missing tools or Docker permissions:** install the named tool, start Docker,
  and verify `docker info` as your normal user. Running the launcher with `sudo`
  creates root-owned files and runs Immich as root, so use your normal account.
- **No years or unavailable archive:** verify the mount and choose the directory
  containing the year folders with `guide --root /path/to/photos`.
- **Server startup fails:** inspect `./photo-triage.sh logs 2023 immich-server`,
  stop following logs with Ctrl-C, fix the reported error, and retry `start 2023`.
- **Favorites synchronization fails:** inspect failed library, metadata, and
  sidecar jobs in Immich's administration interface, retry them, then retry the
  command. A failed finish keeps the database for another attempt.
- **Trash preservation fails:** resolve the named missing file, permission issue,
  or destination collision, then retry `finish <year>`. An interrupted move resumes
  from its manifest without starting Immich or overwriting preserved files.
- **Storage fills up:** stop the year, check `snapshots 2023`, and free space.
  `finish 2023 --yes --cleanup` removes disposable stack data after exporting
  favorites; checkpoints require separate, manual pruning.

## Development checks

```sh
for script in photo-triage.sh lib/*.sh tests/*.sh; do bash -n "$script" || exit 1; done
shellcheck --severity=warning -x photo-triage.sh lib/*.sh tests/*.sh
python3 -B -m unittest discover -s tests -v
```

Tests use temporary archives and mocked Docker, HTTP, and browser actions. They do
not start containers or touch the real archive. Compose configuration tests only
need the CLI, not a running daemon.

GitHub Actions runs these checks on pushes and pull requests. To test the real
pinned Immich containers, run the opt-in smoke test:

```sh
bash tests/smoke_trash.sh
```

It generates synthetic images under `/tmp`, uses an isolated Compose project and
model volume, and tests Delete → Trash → Finish → `.deleted/`, sidecar preservation,
and exclusion after restart/rescan. It removes its containers, volume, and temporary
data afterward. It requires Docker access, Python 3, and the host tools listed above;
images are downloaded if needed. Machine-learning features are disabled in this
test's server configuration to avoid model downloads. Your archive is not used.

## License

Public domain under [The Unlicense](LICENSE).
