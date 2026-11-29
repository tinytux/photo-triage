# Photo Triage v2 review workflow plan

The dedicated local web app will have **one persistent Review inbox**. Each scan adds newly discovered photos and videos. The reviewer chooses a capture-date range and can publish ranges in any order. Publication history belongs to individual files. Every calendar date stays open to later arrivals. [V2 architecture](architecture.md)

## Accepted review interface

| Task | Chosen interface | Status |
|---|---|---|
| Browse pending media | Day Grid grouped by capture day | Implemented |
| Start or resume a range | Pick on the grid, with fixed membership and a saved position | Implemented |
| Reject, rate, or favorite | Large preview of one item, a thumbnail filmstrip, and Previous / Next controls | Implemented |
| Compare photos | Pinned reference on the left, review candidate on the right | Implemented |
| Find bursts in Day Grid | Inline strip with a shortcut to Pinned reference | [Implemented](day-grid-bursts.md) |
| Confirm publication | Chronological grid with Keep/Reject labels and a publication summary | Implemented |
| Browse accepted years | Year albums with selectable covers and counts | Implemented |
| Edit accepted metadata | Change stars and favorite in the preview | Implemented |
| Remove and restore accepted media | Local trash with explicit restore | Implemented |

Large preview opens on the saved item. The reviewer can reject or undo rejection, set or clear a 1–5 star rating, and toggle a favorite independently. Every item starts as a keeper. Show the keep and reject counts as decisions are saved. [Decision controls wireframe](../work/review-decision-wireframes.html#focus)

### Lifetime of review changes

- **Pause or close the app.** Save the range, position, and draft changes in local JSON. Resuming continues the same review, including changes made before the pause.
- **Abort review.** Discard the entire active review draft, including favorite toggles, rating changes, and rejection marks. All items return to their pre-review state, including any existing ratings and favorites. Staged media, source files, yearly copies, XMP sidecars, and prior publication and rejection history stay intact.
- **Finish and publish.** Use the Chronological grid on the confirmation screen. Group the fixed review selection by capture day and label every photo or video Keep or Reject. Show the counts, destination, Back to review, and Confirm publication beside the grid on a laptop and below it on a narrow screen. Confirmation commits the draft. Copy keepers and their metadata into the yearly folders. For each rejected item, durably record its original hash before removing its triage copy. Source files stay read-only throughout. Once publishing starts, an interruption resumes the confirmed operation.

## Approaches considered

| Approach | Effort | What you gain and what you give up |
|---|---|---|
| **Keep Photo Triage and run it only on the laptop** | Low | Keeps the Immich interface, similarity groups, and existing rejection history. Still requires Docker, Immich, a working copy, and a publish step. [Current workflow](../README.md) · [Immich duplicate review](https://docs.immich.app/features/duplicates-utility/) |
| **Rapid Photo Downloader plus digiKam** | Low | A practical way to try desktop review without writing code. Rapid Photo Downloader remembers filenames, sizes, and modification times, so a renamed or retimestamped copy can return. Use this for a pilot with disposable copies. [Rapid Photo Downloader documentation](https://damonlynch.net/rapid/documentation/) |
| **digiKam plus a file-based import and publish tool** | Medium | Gives you side-by-side photo comparison, video playback, stars, and favorites. XMP sidecars and JSON preserve the decisions even if you replace digiKam. [Light Table](https://docs.digikam.org/en/light_table/lighttable_overview.html) · [Video support](https://docs.digikam.org/en/supported_materials/movie_formats.html) · [XMP settings](https://docs.digikam.org/en/setup_application/metadata_settings.html) |
| **Build a dedicated review app** | High | Put comparison, playback, ratings, rejection, and publishing in one interface. Run it on the laptop or host it on Proxmox with a one-way export to the laptop. This is worth considering if switching between digiKam and the publishing tool gets in the way of regular review. |

## A review session

- **Launch after transferring media.** On manual startup, scan all configured input folders and their subfolders read-only. This includes the PhotoSync SMB folders and the laptop folder for received files. Stage new media locally. An interrupted scan can restart and reuse verified files. If a source is unavailable, report it and allow review of staged media.
- **Resume in the inbox.** Day Grid is the default inbox layout. Show pending photos and videos in a full-width chronological grid grouped by capture day. Save the last selected item so a new scan can insert older photos while preserving the reviewer’s place. Eligible same-device sequences appear as expandable inline strips. An “Added this scan” filter remains an option. Review videos individually.
- **Choose a range and review.** Use **Pick on the grid**. Select one capture day at its heading, then optionally select a second day to include every day between them. Show the pending item count before the reviewer chooses **Start review**. Starting a review saves the IDs of those items. Reopening the app restores that selection and the last selected item. New arrivals within those dates join the inbox for a later pass. Every photo and video in the saved range starts as a keeper. The reviewer marks unwanted items for rejection and can independently assign 1–5 stars or a favorite. An untouched item stays a keeper, even if the reviewer never opens it. Save each decision in the review draft as it is made so pausing or closing the app preserves the work for later.
- **Compare photos.** In a review with at least two photos, pin the selected photo on the left. Browse other photos from the fixed review on the right. Stars, favorites, year assignment, and rejection apply to the candidate. Rejecting advances to the next candidate when available. Undoing a rejection keeps the current candidate selected. Pinning a new reference preserves both photos’ decisions. Pause or restart resumes the saved pair. Close comparison to review videos individually. [Comparison wireframes](../work/side-by-side-review.html)
- **Review undated items.** Start a fixed review from the Undated group. Assign each keeper a four-digit archive year in Large preview. Rejected items need no year. The assigned year is a draft decision and follows the same pause, resume, and abort rules as ratings. The confirmation grid shows the destination year for each keeper.
- **Finish review and publish.** Pausing leaves the range open. When the reviewer chooses to finish, show the range and counts of keepers, rejections, and any unresolved items. One confirmation publishes the eligible keepers and records the rejections. For example, in a range of 20 photos, rejecting 3 publishes the other 17, whether rated, favorited, or untouched. Copy each keeper into the appropriate flat yearly folder with an adjacent XMP sidecar for ratings and favorites. Retry an interrupted publish using the same confirmed decisions. Other pending items stay in the inbox. Later removal of a source file has no effect on a published keeper.
- **Prevent rejected items from returning.** Record the original file’s SHA-256 and source references in JSON before removing its triage copy. Future scans silently skip identical bytes, even under a new name or from a different source. A resized, recompressed, or otherwise changed file with a previously unseen hash enters the normal review inbox. Explicit recovery of an inbox rejection requires an available source copy.

**Preserve the original Modified time.** Record the first input file’s filesystem Modified time in nanoseconds, set it on each yearly copy, and verify it before marking the item published. A new filesystem Created time is acceptable. Omit the original Created time from the JSON history. The capture date determines the year folder for dated items. Undated keepers use their assigned year.

### Late arrivals

Suppose September has already been published. A later scan finds four genuinely new September photos and twenty October photos. All 24 enter the inbox under their capture dates. The reviewer can select and publish October first. The four September photos stay pending. Selecting September later brings up these four, and publishing adds their keepers alongside the previous September keepers. Another scan of the same inputs produces zero new items.

## Manage accepted years

Open **Accepted years** alongside the Review inbox. Start with the current year and offer every existing year folder, including folders created before v2. List the photos and videos actually present and read their ratings and favorites from available XMP sidecars. A late publication appears in its year on refresh. The chosen layout is **Year albums**. Each year has a cover and count above the selected year’s grid. Selecting a photo or video opens its preview. Refresh reflects manual archive changes. [Gallery wireframes](../work/accepted-year-browser.html)

The review and gallery previews support Left/Right for the previous/next item, Space for favorite, 1–5 for stars, and 0 for unrated. In Large preview, Del marks the selected item for rejection and advances one place in the saved review. At the end it stays on the last item. Del on a marked item clears its rejection and keeps the selection in place.

- **Edit metadata.** Allow setting or clearing 1–5 stars and toggling favorite directly in the gallery. Save each edit immediately to the adjacent XMP sidecar, creating it if needed and preserving unrelated metadata. Keep the media bytes and filesystem Modified time intact.
- **Move to trash.** Press **Del** in the accepted-item preview or use its button. Confirm the filename and year. Before moving anything, durably record the removal, the media’s SHA-256, and its original archive path in local JSON. This also covers older assets without a v2 publication receipt. Move the year-folder copy and its sidecar, if present, to local trash. Phone and external input folders remain read-only.
- **Restore explicitly.** A Restore action in Trash returns the media and sidecar to their year folder and preserves the original Modified time. If the target name is occupied, preserve the existing file. Retain the hash history after restoration so the source stays recognized. Trash and restore must be resumable after interruption, including between moving the media and its sidecar.
- **Empty trash.** Confirm the displayed count to permanently remove the stored media and XMP. Keep the SHA-256 journal so future scans skip identical files. Items added after confirmation and moves or restores still in progress stay outside that operation. After interruption, choose **Empty trash** again to finish.
- **Respect removal on every retry and scan.** Publication retries and later imports skip completed hashes. This remains true while an item is in trash and after a manual file-manager deletion of a published keeper. An unseen hash enters normal review, even when the picture looks identical. Only an explicit restore returns a trashed copy to its year folder.

**Implementation order.** Year album browsing, XMP edits, local trash, and explicit restore are implemented on pt2. Verify with disposable media from both a v2-published year and a pre-v2 folder. Move a keeper to trash, rescan a renamed identical copy and a recompressed version, then restart and restore. The changed version should be the only new inbox item. Verify the restored media, XMP, and Modified time.

## Build, migrate, and verify

The first inbox milestone is implemented on `pt2`: recursive scanning, verified local staging, content-based deduplication, Day Grid, and saved selection. Day-heading range selection and resumable reviews are also implemented. One saved review retains its membership and position across restarts. Returning to the inbox pauses it. Large preview now saves ratings, favorites, and rejection marks as a reversible JSON draft. **Abort review** discards that draft and keeps every item pending. **Finish and publish** now previews the counts, freezes confirmed decisions, writes XMP sidecars, and records published and rejected hashes. Automated tests cover a partial publication, restart, filename collisions, and manual deletion.

**Pilot status.** Two copy attempts with a disposable JPEG and MP4 on the laptop’s archive filesystem (ext4) preserved the input Modified times exactly. Both copies received new Created times. This matches the accepted Modified-time policy. A separate disposable JPEG and MP4 review completed through the publication API on the laptop. Both yearly copies matched the input bytes and nanosecond Modified times, had adjacent XMP sidecars, and omitted Created from their JSON receipts. The sample inbox pilot also completed two reviews with seven keepers and four rejections.

- Reuse the current scanner, year assignment, stable hashing, and atomic file-write code where applicable. Use one local writer and a small pending-operation journal. Verify copies before finalizing them, resolve filename collisions deterministically, and record rejections before unlinking files.
- Test arrivals both during an open September review and after September has been published. Restart during review and during publish. Verify that the original selection survives, October can publish first, and late September arrivals stay pending for their own pass. Pilot on a disposable batch with JPEGs, MP4s, an MPEG clip, and a received image missing its date. Verify XMP ratings and favorites, original bytes, the exact Modified time, renamed rejections, and filename collisions.
- Test rollback across a restart. Start with a previously rated item, change its stars, toggle a favorite, mark a rejection, pause, restart, and abort. Verify the pre-review metadata, staged files, and permanent history. Repeat and finish to verify the decisions are committed once.
- Exercise both deletion cases. Delete a source after publication and verify that the yearly copy stays. For a second published file, manually delete its yearly copy, reintroduce identical bytes under a different name, then rescan and publish another item. Verify that the deleted copy stays absent and the file stays out of the inbox.
- Before cutover, finish or reconcile active Immich reviews. Dry-run migration from the published archive, XMP sidecars, and existing JSON hash history. Carry forward rejected hashes, including older known hashes linked to the same item. Confirm keeper counts, ratings, and favorites before switching over. The pilot leaves the existing archive and review state available for rollback.
