# Contact-sheet review with per-item idempotent publish

**Status** Accepted

## Context

The review interface was a Large-preview-only flow: a fixed day range was reviewed one item at a time, and publication was gated by a confirmation token that froze the exact decision set in `review.json` (`GET/POST /api/reviews/{id}/publication` with a SHA-256 token over ids + decisions + destination). The confirmation screen showed a chronological grid with Keep/Reject labels. Alternatives were explored as wireframes in `work/` (contact-sheet review, streaming queue, multi-up compare, batch actions); the contact-sheet review with idempotent publish was chosen. The per-item publish loop in `Inbox.finish()` already skips hashes present in `/data/history/`, so the token freeze is not needed for crash safety — the hash journal is the source of truth.

## Decision

- **Contact sheet is the only review surface** (`pt2/frontend/src/ContactSheet.tsx`): the fixed review range renders as a tile grid grouped by capture day. Arrow keys move tile focus; `Del` rejects/undoes (tile dims), `1–5`/`0` set/clear stars, `Space` toggles favorite; Keep/Reject counts update live. A segmented toolbar filter **All / Keepers / Rejects** hides filtered-out tiles from the grid (session-only view state, not persisted; focus skips hidden tiles; counts always show both). The Day Grid inbox is unchanged.
- **Large preview becomes an overlay**: `Enter` opens it on the focused tile; inside the overlay `←`/`→` navigate and `Del` rejects-and-advances without leaving the overlay; `Esc` closes it and returns to the sheet at the same position. Pinned side-by-side comparison becomes an overlay on top of the sheet. Videos are reviewed via the overlay.
- **Publication is per-item idempotent, no confirmation token.** `GET /api/reviews/{id}/publication` returns only a summary (keep/reject counts, destination, per-year split, blockers such as an undated keeper without an assigned year). `POST /api/reviews/{id}/publication` takes an empty body; the first call snapshots entries and the scratch directory into the `review.json` job journal and runs the loop. Resume skips finalized hashes. The confirmation screen shrinks to a summary dialog with one Confirm button; the chronological Keep/Reject grid is removed because the contact sheet already shows every decision live.
- **No backwards compatibility.** The token computation and comparison, the `PublishConfirmation` model, the confirmation-grid UI, the superseded `work/finish-and-publish-*` and `work/publish-grid-wireframes.html` wireframes, and the token/freeze wording in the docs are deleted outright. A `review.json` containing a legacy token-based publication job is discarded on load; its unpublished draft decisions are lost, but staged media, history receipts, and archive copies stay intact.

## Consequences

- Publishing is one click plus a summary dialog instead of a full confirmation grid; interruption recovery needs no token round-trip, only "skip finalized hashes".
- Once publishing starts, edits and abort are refused (409) and only resume is possible; published items are permanent and undone via Trash/restore, as before.
- Unchanged invariants: hash receipt written before the staged copy is removed, verified hard-link copies with exact Modified time, collision suffixing, writer lock, scan/publish mutual exclusion, pause/abort of unpublished drafts.
- Implementation touches `pt2/app/main.py`, `pt2/app/inbox.py`, `pt2/app/publish.py` (token removal), new `pt2/frontend/src/ContactSheet.tsx`, a slimmer `PublicationPreview.tsx`, overlay routing in `main.tsx`, tests in `pt2/tests/` and `pt2/frontend/tests/`, and doc updates (`docs/local-photo-triage-plan.md`, `docs/architecture.md`, `README.md`). See [workflow plan](../local-photo-triage-plan.md).
