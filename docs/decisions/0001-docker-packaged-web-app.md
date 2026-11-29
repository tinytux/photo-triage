# Use a Docker-packaged Python API and React frontend

**Status** Accepted

## Context

Photo Triage will be used a few times a year and maintained by coding agents. The laptop is the first host and Proxmox on the LAN is a possible future host. The project already has Python source-scanning code and regression tests. Review needs a browser interface for keyboard navigation and side-by-side comparison.

## Decision

- Use Python and FastAPI for the API and ordinary Python modules for media and publishing logic. Use React and TypeScript for the browser, with Vite to build static assets.
- Package the compiled frontend and API in a single runtime image. Keep build and test tools in Docker build stages and use Compose as the entry point for running and checking v2. Commit dependency lockfiles and pin the base images.
- Serve the UI and API from one origin. Publish the laptop port on loopback and keep v2's Compose project separate from the existing Immich workflow.

## Consequences

The host needs Docker and a browser. Future agents can run the same checks as CI and upgrade the dependencies in a controlled build. Two language toolchains are required at build and test time. The runtime runs Python, serves the bundled frontend, and includes ExifTool and FFmpeg for local media processing. Compose mounts read-only inputs and one writable state directory for staged originals, previews, and JSON records. An optional separate writable bind mount exposes the yearly destination to the publisher. Reviewing requires only the inputs and state directory.

The same image can move to Proxmox once LAN access and storage configuration are designed. Revisit this deployment decision when that work starts.
