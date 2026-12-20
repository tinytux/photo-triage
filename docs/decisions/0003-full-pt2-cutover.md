# Full cutover to the pt2 review app

**Status** Accepted

## Context

Photo Triage originally ran as an Immich-based workflow: a Python CLI at the repository root managed Immich containers per year, synchronized decisions via the Immich API, and published results to flat year folders. A dedicated local web app was built under `pt2/` to replace it, with its own Compose project, FastAPI backend, React frontend, and CI workflow. The pt2 app is now the sole workflow; the legacy Immich-based code and documentation have been removed.

## Decision

- Make `pt2/` the only application. Delete the legacy root-level CLI (`photo-triage`, `photo-triage.sh`), the `lib/` Python modules, the root `docker-compose.yml` and `.env.template`, the root `tests/` directory, and the legacy CI workflow (`.github/workflows/checks.yml`).
- Remove all documentation describing the Immich workflow (`docs/phone-sync.md`, `docs/pve-setup.md`) and update the remaining docs to describe pt2 as the sole application.
- Record this cutover as the accepted state. The legacy code remains recoverable from git history if ever needed.

## Consequences

- The repository is smaller and has one clear entry point: `docker compose -f pt2/compose.yaml`.
- CI runs only the pt2 checks (`.github/workflows/pt2-checks.yml`).
- Agents working on this project no longer need to consider the legacy Immich workflow or maintain dual documentation.
- The published archive, XMP sidecars, and hash history on the user's machines remain valid; the app continues to read pre-v2 year folders and legacy XMP sidecars.
