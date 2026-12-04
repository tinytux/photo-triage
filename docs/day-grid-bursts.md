# Burst grouping in Day Grid

**Implemented on pt2.** Day Grid shows each burst as an expanded **Inline strip** in capture order. Collapse it to save space, or select a reference and compare its members. [Original layout alternatives](../work/day-grid-bursts.html)

Bursts group *consecutive shots from one phone*; the separate [Duplicates view](day-grid-duplicates.md) groups *resized copies of the same photo* across days and devices by perceptual hash.

## What qualifies

Treat a burst as a suggestion that consecutive shots are worth comparing. The grouping rule is **at least three photos from the same identified phone, at most two seconds between neighbors, spanning at most ten seconds from the first shot**. The thresholds are pilot values. Two-photo sequences remain available through ordinary Pinned reference.

1. Work within one capture day of the pending inbox. Order by capture time, including original subseconds when available, then filename and content hash to break ties. Use an embedded original capture time with at least seconds precision. Filename dates, assigned years, and filesystem Modified times are insufficient for this rule.
2. Identify a phone by a stable camera serial when available, or a user-configured per-phone source directory such as a dedicated PhotoSync device subfolder. Resolve a file against the most specific configured directory. Model names alone can describe multiple phones. A mixed or ambiguous source without a reliable identifier stays ungrouped.
3. Walk the ordered items once. A different device, an ineligible item (including a video), a day boundary, or a gap greater than two seconds ends a run. Once the next photo would take the run beyond ten seconds, start a new run with that photo. Display qualifying runs in their original slot and shorter runs as individual photos. Group only consecutive entries so that expansion always reproduces Day Grid order.
4. Count underlying files. A day containing a four-photo burst, two individual photos and one video still has seven pending items. Exact-content deduplication happens before grouping. The cover is the earliest member and carries no quality score.

**Local sample.** A read-only check of the existing disposable input found 19 distinct JPEGs and two videos. Of the JPEGs, 13 supplied an original capture time, subseconds, and camera make/model. None exposed a camera serial or burst-named tag in the inspected metadata. These results favor a per-phone folder mapping. Calibrate the time thresholds against a known burst and a sequence of unrelated quick shots from each phone before enabling grouping.

## From Day Grid to publication

- Expand a group to see filenames, times and thumbnails. Select a member and choose **Compare 4 photos**. The number is always the exact scope. This starts a review containing just those four hashes, pins the selected photo on the left, and selects the next member on the right (the preceding member when starting at the end). Picking the day heading still selects all seven items for a normal range review.
- The group entry point validates the exact ordered hashes under the existing inbox lock before saving. If a scan has changed the group, refresh and show the revised members for confirmation. An existing active or paused review keeps priority. The grid may expand other bursts, but offers **Resume existing review** until it has been finished or aborted.
- The app saves the group's fixed membership, pinned reference, right-hand candidate and draft decisions in the existing review journal. Later arrivals remain pending for another pass. Restoring a session uses the saved hashes even if the visible grouping later changes. Closing comparison returns to single-photo review of the same group.
- Reuse the current Pinned reference controls, including Del to mark and advance and Del on a marked candidate to undo and stay. Every member starts as a keeper. Pause saves the draft, Abort discards it, and Finish and publish shows the individual Keep/Reject tiles before confirmation. The group has no bulk-reject action or independent publication receipt.

## Storage and configuration

New staged records use version 2. The scanner reads the original camera-local clock with up to nine subsecond digits and stores the available camera serial in item JSON. On each scan it also enriches older pending photos that used an embedded original clock, even if the source has disappeared. A matching reading from the staged original is written atomically. Missing evidence leaves the item individually reviewable.

Set `PT2_DEVICE_FOLDERS` to a JSON mapping of absolute **container** paths to phone labels for sources without serial numbers. Only map directories dedicated to one phone. The deepest matching directory wins for each source. Conflicting labels across a file's source paths leave it ungrouped. Group membership is derived on demand and the confirmed review is saved by hash. [Configuration example](../README.md#photo-triage-v2)
