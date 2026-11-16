# Phone sources and synchronization

Photo Triage reads configured sources without modifying them. The published archive and durable state stay on the laptop or an attached drive; local and remote reviews use separate working copies. Keep the archive, private profile, settings and entire state directory together in independent backups. Source IDs must remain stable.

## Setup

Install Python 3.11+, rsync and ExifTool on the laptop, plus Docker and Compose for local reviews. For remote reviews configure noninteractive SSH to Proxmox. Copy [the example profile](phone-sync.example.json) to a private `.photo-triage-sync.json` and set the source paths, `archive_root`, `state_root`, and remote fields for your installation. Roots must be separate; source paths must not contain symlinks. `remote.ssh_options` can supply additional SSH options.

In `.photo-triage.toml`, set:

```toml
sync_config = ".photo-triage-sync.json"
exiftool = "/usr/bin/exiftool"
```

Protect both private files. The example profile uses `/srv/media/sync` for the archive and `/srv/media/photo-tirage/source-sync` for state. Local working copies are kept under `working/` in the application directory; remote copies use the profile's `remote.working_root`.

## Everyday use

Run `./photo-triage` and choose **Review photos**. Start a year locally when offline or remotely when people on the LAN need access. A remote session does not depend on the laptop remaining on. Participants may rate, tag, favorite, and move assets to Trash, but must not empty Trash or permanently delete assets.

On reconnect, ask participants to pause editing and choose **Sync changes and new photos**. Sync saves decisions and sidecars to the archive, represents Trash under `.deleted/`, copies new archive and phone photos to the review, scans them, and leaves Immich running. Trash originals remain available in Immich; restoring one there is reflected on the next sync. Missing or unmounted source folders are reported, not interpreted as removals. Source hashes and rejection history prevent rejected originals from being imported again.

Choose **Finish and publish** before switching a year between laptop and Proxmox. A destination is staged and verified from the published archive, with previous working data retained for recovery. Checkpoints, comparisons, conflict resolution and source year assignment are in the guide's advanced menus.

An interrupted sync leaves a journal. Retry Sync after reconnecting; the independently supervised remote guard restarts Immich when safe. If a conflict or verification failure is reported, retain the journal and both copies until the difference has been resolved. Do not manually replace a populated working year with an empty directory.

## Replacing the worker

Finish and publish years first. Keep the archive, profile and sync state available. After the old container has been removed separately, select **Manage the installation → Recreate remote worker** and select published years. The container ID must be free: Photo Triage never destroys an existing container. The action checks Proxmox resources, creates the worker, deploys the current application, and restores and verifies complete selected years, including `.deleted/` and sidecars. Restored stacks remain stopped. An interrupted setup leaves its container for inspection; remove it separately before retrying.

A new Immich database uses `admin@local` / `admin` by default. If the password changes in Immich, update the worker's private `.photo-triage.toml` as well.

## Phone albums

When both `user1` and `user2` sources are configured, Photo Triage maintains
**User1** and **User2** albums in each managed year's Immich instance. A
photo present on both phones is assigned to the first recorded source. The
albums are synchronized after starting a review and adding phone photos. To
retry for an active year, run `./photo-triage albums 2026` on the workstation.
Paused years synchronize when restarted.

Album membership is managed: manual changes can be corrected on the next sync.
Assets in Trash are never restored or removed from Trash by album sync. Photos
without a known first source are reported, and membership removals are deferred
when source or Immich inventory is incomplete. An existing same-named album is
not automatically adopted. Album IDs are recorded per worker and Immich library;
after database replacement, existing same-named albums require inspection.
