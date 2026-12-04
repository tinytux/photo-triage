# Detect possible resized copies with the imagehash library

**Status** Accepted

## Context

The Duplicates view needs to recognize a photo after it was resized or recompressed by a messenger or e-mail client, so exact SHA-256 deduplication is not enough. The [imagehash](https://github.com/JohannesBuchner/imagehash) Python library (Pillow backend) is used to detect similar photos.

## Decision

- Fingerprint every scanned photo with `imagehash.phash` (hash_size 8 → 64 bits), stored as a hex string with algorithm id `imagehash-phash-8` in version-3 `item.json` and in publication/rejection receipts.
- Match at Hamming distance ≤ `PT2_DUPLICATE_HAMMING_MAX` (default **10/64**, a pilot value). Pending photos are grouped by union-find; published and rejected receipts contribute matches. Photos only; exact-content dedup by SHA-256 still runs first and remains the file identity. A match is a suggestion and never auto-rejects.
- Add `imagehash` and `pillow` to `pt2/pyproject.toml` and regenerate `pt2/uv.lock` in the checks image.

## Consequences

- One more runtime dependency (imagehash pulls numpy, scipy, PyWavelets); the runtime image grows accordingly.
- Measured on synthetic media: the same scene resized to 1/2, 1/4 and 1/8 of the original gives Hamming distances 0, 2 and 10; unrelated scenes measure 26. A gradient test pattern is unstable as a fixture and solid-color images hash-collide, so tests use `testsrc` and assert by name, not by absolute group counts.
- Calibrate `PT2_DUPLICATE_HAMMING_MAX` against real messenger copies of known photos before tightening it. See [matching rules](../day-grid-duplicates.md).
