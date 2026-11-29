# Photo Triage maintenance handoff

For the next coding agent, including Mistral Large 4. Start here on a fresh checkout. The user reviews family photos a few times a year and expects to resume after months away, a laptop restart, or a disconnected share. Their priorities are local ownership, inspectable files, and confidence that a rejected photo stays rejected.

## First five minutes

1. Run `git status --short --branch` and `git log -8 --oneline --decorate`. The v2 baseline checked on 2026-11-30 was **branch `pt2`, commit `a6242bc` (`Handle bursts`)**. At handoff the local branch was seven commits ahead of its local `origin/pt2` tracking ref. On another machine, `git log -1 a6242bc` will tell you whether that object is present. If the checkout looks like an Immich-only project, establish which revision you have before writing code.
2. Read the repository instructions, accepted workflow, architecture, and stack decision. The workflow plan contains both the selected design and alternatives considered along the way. The **Accepted review interface** table records what shipped. [AGENTS.md](AGENTS.md) · [Workflow plan](docs/local-photo-triage-plan.md#accepted-review-interface) · [Architecture](docs/architecture.md) · [Stack decision](docs/decisions/0001-docker-packaged-web-app.md)
3. Use source code, synthetic fixtures and aggregate counts in the agent session. Family photos, thumbnails, XMP, source paths and live decision records belong on the user's machines or LAN. This applies to tool output sent to a hosted coding model as well as to application features. The agent's own shell, browser, Docker access and approvals depend on its host. All project verification below works from the repository with Docker Engine and Compose.

## Choose the right application

| | Dedicated review app (v2) | Existing Immich workflow |
| --- | --- | --- |
| Entry point | `pt2/app/main.py:create_app` serves FastAPI and the built React/TypeScript UI from one origin | Root `./photo-triage` calls `lib/python_app.py` |
| Deployment | `pt2/compose.yaml`, laptop loopback, default port 8082 | Root `docker-compose.yml`, local or remote Immich workers |
| Verification | Isolated Docker checks and v2 CI | Root `tests/` and its own CI |
| Operating guide | [V2 README](README.md#photo-triage-v2) · [V2 CI](.github/workflows/pt2-checks.yml) | [Phone synchronization](docs/phone-sync.md) · [Proxmox setup](docs/pve-setup.md) · [Legacy CI](.github/workflows/checks.yml) |

The user created `pt2` to protect the working Immich setup on `main`. Keep v2 changes in its own application. V2 already browses older flat year folders with no v2 receipts. Importing legacy rejection history and deploying v2 to Proxmox remain future work. Before a cutover, dry-run migration on copies, reconcile active Immich reviews, and verify counts, XMP and historical hashes. Browsing a legacy archive alone cannot recover its past rejections.

## Follow one photo through v2

| Stage | Durable state and behavior to preserve |
| --- | --- |
| **Arrive** | Android PhotoSync finishes copying to SMB before triage starts. Other files arrive in a Linux folder. Startup or **Scan again** reads inputs recursively. Verified staging lives in `/data/items/<sha256>/` with original bytes, `item.json` and a preview when available. The first source supplies the authoritative filesystem Modified time in nanoseconds. An unavailable source leaves staged items reviewable. |
| **Review** | One persistent inbox, one open review. Starting a range freezes ordered hashes in `/data/review.json`. A late September upload can wait while October is published. Every member starts as a keeper, including unopened items. Rejection, stars, favorite and assigned archive year are draft changes. Pause/restart retains them and the selection. **Abort review** drops the draft. An undated keeper needs only a year. An undated rejection needs none. |
| **Compare** | Pinned reference stays on the left. Navigation, stars, favorite and rejection act on the candidate on the right. Videos use single-item review. In Day Grid, **Compare N photos** freezes exactly the displayed burst hashes, whereas choosing the day includes every pending item on it. Burst membership is a viewing aid. Each photo keeps its own decision and receipt. |
| **Publish** | **Finish and publish** previews a chronological Keep/Reject grid. Confirmation binds the review, membership, decisions and destination. Keepers go to a flat year folder with an adjacent `filename.ext.xmp`. Rejections get a receipt before staged bytes are removed. Copy and verify the exact input Modified time. A new Created time is acceptable. Capture date or the manually assigned year determines the folder. |
| **Manage accepted years** | Year albums reads files actually present on disk, including pre-v2 years. Stars and favorites save immediately to XMP. Preserve unrelated properties. Read appended XMP before legacy `stem.xmp`. A shared stem sidecar may belong to a sibling. Archive removal moves media and its sidecar to local Trash. Restore is explicit and handles name collisions. Empty trash removes confirmed payloads and retains hash history. |

**A regression worth testing on every change to import or deletion.** Reject a disposable photo, rename its source file and scan again. Identical bytes must stay out of the inbox. A recompressed version with a new hash enters normal review. Likewise, manually deleting a published keeper must survive rescan and publication retry. Losing a source later must leave the yearly copy intact. The durable evidence is `/data/history/<sha256>.json` and the hashes in `/data/trash/*.json`. Back up the complete `/data` directory with the archive, including the archive’s hidden `.pt2-trash/` payloads. A clean Git checkout supplies the code. Those two data locations supply the user’s work.

## Where to make a change

| If the issue concerns… | Begin here |
| --- | --- |
| Scan, deduplication, migration of pending records, fixed membership, saved position | [Inbox and review transitions](pt2/app/inbox.py), [capture metadata and renditions](pt2/app/media.py), [API contracts](pt2/app/main.py) |
| Missing burst or incorrect grouping | [Grouping rule](pt2/app/bursts.py), [Day Grid](pt2/frontend/src/DayGrid.tsx), [device evidence and boundary cases](docs/day-grid-bursts.md) |
| Wrong item receives a rating or rejection | [Preview keyboard queue](pt2/frontend/src/previewKeys.ts), [Large preview](pt2/frontend/src/LargePreview.tsx), [request and selection handling](pt2/frontend/src/main.tsx) |
| Confirm, retry, timestamps or filename collisions | [Publication preparation and file operations](pt2/app/publish.py), `Inbox.publication_summary` and `Inbox.finish`, [confirmation UI](pt2/frontend/src/PublicationPreview.tsx) |
| Gallery, XMP or Trash | [Archive discovery](pt2/app/albums.py), [XMP edits](pt2/app/album_metadata.py), [trash journal and recovery](pt2/app/trash.py), [Year albums](pt2/frontend/src/YearAlbums.tsx), [Trash UI](pt2/frontend/src/Trash.tsx) |

Three details are easy to miss when editing one layer in isolation.

- **Identity has several meanings.** The inbox SHA-256 identifies original media bytes. The gallery version token hashes a path and file stat fields to detect stale edits. A trash journal keyed by that version stores the actual media hash separately. A publication token binds a confirmation to a draft and destination. Use the corresponding identity in each operation.
- **A successful response follows a durable write.** Run one Uvicorn worker per state directory. The process holds `/data/writer.lock`. An in-process mutex also serializes mutations with the background scanner. Preserve atomic JSON replacement, directory fsync, archive identity checks and the order of receipts and file operations. Publication and Trash rely on hard links on the destination filesystem. Reuse their retry paths after an interruption. A second request can arrive after a successful write whose HTTP response was lost. Treat journals as recovery data.
- **Keyboard actions depend on the screen.** In review, Del marks and advances, stops at the last candidate, and clears an existing mark in place. Rejection and advancement are saved together. In Accepted years, Del opens the move-to-Trash confirmation. Left/Right navigate, Space toggles favorite, 1–5 set stars and 0 clears them. Focused fields and video controls own their keys. The queue waits for acknowledged selection changes so a fast “next, five stars” rates the intended photo.

## Build, test and diagnose

Run these from the repository root. The first command builds and checks the same images and code paths used by v2 CI. The second is an optional focused run while developing a publication fix.

```sh
docker compose -f pt2/compose.yaml run --build --rm checks
docker compose -f pt2/compose.yaml run --build --rm checks python -m unittest discover -s tests -p 'test_publish.py' -v
```

At the handoff baseline, the full suite passed 19 Python tests, TypeScript checking and 7 Playwright tests against the built application. The checks service uses disposable media and has no live media mounts. The host needs no Node, Python, ExifTool or FFmpeg installation for v2. Keep base-image pins and both dependency lockfiles in sync with intentional upgrades. [Dockerfile](pt2/Dockerfile) · [Compose](pt2/compose.yaml) · [Backend tests](pt2/tests/) · [Browser tests](pt2/frontend/tests/)

When applying a change to the configured laptop app is in scope, run `docker compose -f pt2/compose.yaml up -d --build --wait app`. With the default port, `curl -fsS http://127.0.0.1:8082/healthz` checks the running service. Startup automatically scans inputs. For UI verification, use the checks service or separate disposable inputs, state and archive. Publish, restore and Empty trash all change real files on the configured app.

| Symptom | First inspection |
| --- | --- |
| Scan completes with zero additions | Inspect `GET /api/scan` locally for input availability, issues and checked count. Compose defaults to placeholder folders. Existing or finalized hashes also yield zero additions. Host binds are set in `pt2/.env`. `PT2_SOURCES` and `PT2_DEVICE_FOLDERS` use **container paths**. |
| Photos are close in time but there is no strip | Check for three consecutive same-device photos on one day, at most two seconds between neighbors and ten seconds overall. Inspect original EXIF clock precision and serial or dedicated-folder mapping. A filename date, model name or Modified time alone is insufficient. |
| Publication or restore stops partway | Read the blocker and journal locally. Check the original archive is mounted, writable, separate from inputs and state, and supports the required filesystem operations. Use the saved operation to resume. Exercise failure injection on a disposable copy before changing recovery logic. |

## Working with the owner

The owner wants enough architectural context to direct future agents and expects agents to implement and verify the work. When asked for options or wireframes, present the choice before implementing it. Previous layout explorations live under [work/](work/). Record an accepted choice and its implementation status in the workflow plan. Update the architecture overview and affected decision record when boundaries or deployment commands change. A request for a commit message calls for proposed wording.

For an implementation task, trace one user action from its React event through the FastAPI handler, durable write, response and restored screen. Choose a regression test that would fail on the reported behavior. For state changes, include an older record or a restart at the relevant write boundary. For keyboard changes, exercise the built UI with rapid keys and focused inputs. Report the actual test results, any deployment performed, and remaining limitations separately.

A first prompt for a fresh Mistral session

> Read `handoff.md` and `AGENTS.md`, then check the current branch and working tree. My requested change is **[user-visible outcome]**. Follow the existing code path, preserve review and hash history across restarts, and verify the result with disposable media using the v2 Docker checks. Tell me how to try it and what remains unverified.
