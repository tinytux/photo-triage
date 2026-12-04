# Possible-duplicate detection (Duplicates view)

**Implemented on pt2.** The **Duplicates** navigation entry lists groups of pending photos whose perceptual hash matches another pending photo or a finalized history receipt. [Original wireframe variants](../work/duplicates-view.html) — the shipped layout is Variant A, one list row per group.

## What qualifies

A match is a suggestion that a pending photo may be a resized or recompressed copy of something already known. Matching is independent of capture day, device, and burst membership. Exact-content deduplication by SHA-256 happens first and is unchanged; the perceptual hash only compares *different* bytes.

1. Every scanned photo is fingerprinted with the [imagehash](https://github.com/JohannesBuchner/imagehash) library (`phash`, 8×8 → 64 bits, algorithm id `imagehash-phash-8`) and the hash plus pixel dimensions are stored in `item.json` (version 3). Publication and rejection receipts carry the same fields, so later copies can be matched against both published keepers and earlier rejections. Photos only; videos are never grouped.
2. Two hashes match when their Hamming distance is at most `PT2_DUPLICATE_HAMMING_MAX` (default **10/64**, pilot value). Pending photos are grouped by union-find over pairwise matches; each group also collects the closest history receipts.
3. The **reference** shown on the left of a row is, in order: a matching published keeper (served read-only from its year folder), else the largest-resolution pending copy of the group, else the recorded name of a previously rejected original (no image retained). The right cell shows the first pending copy with a "+N more" badge.

## From Duplicates to publication

- **Compare** starts a fixed review whose membership is exactly the group's pending copies, with the reference pinned on the left. The entry point revalidates the ordered hashes under the existing inbox lock; a changed group returns 409 and the view refreshes. An existing active or paused review keeps priority.
- The reference may live outside the membership: a pending item served through the review-media endpoint, a published keeper served from `/api/albums/{year}/media`, or a rejected original shown as context only.
- Every copy keeps its own Keep/Reject decision and its own exact-hash receipt; **a match never auto-rejects or hides a file**. Del marks and advances, Del on a marked copy undoes and stays, and Finish and publish shows the individual Keep/Reject tiles before confirmation. There is no bulk action and no separate publication receipt for the group.

## Storage and configuration

- `PT2_DUPLICATE_HAMMING_MAX` sets the Hamming limit (0–64, default 10). Calibrate it against real messenger copies before tightening it; a too-high limit merges unrelated photos into one group. Measured with synthetic `testsrc` media: resized to 1/2, 1/4 and 1/8 of the original the distance is 0, 2 and 10; an unrelated scene measures 26. Gradient patterns are unstable as fixtures and solid-color images hash-collide.
- Grouping is derived on demand from the pending snapshot plus the receipt index; nothing is persisted per group. The confirmed review is saved by hash in the existing review journal.

[Configuration example](../README.md#photo-triage-v2)
