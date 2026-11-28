# Photo Triage v2 architecture

The v2 foundation runs on the laptop in its own Compose project. Open the local browser page to see the service status. The runtime image serves the built React frontend and the FastAPI API from the same address.

```mermaid
flowchart LR
    Browser["Laptop browser"] -->|Localhost| Service
    subgraph Container["v2 runtime container"]
        Service["FastAPI"]
        Service -->|GET /| UI["Built React frontend"]
        Service -->|GET /healthz| Health["Service status"]
    end
```

## Where to change what

| Area | Location |
| --- | --- |
| API and serving the frontend | [`pt2/app/`](../pt2/app/) |
| Browser UI, TypeScript, and Vite | [`pt2/frontend/`](../pt2/frontend/) |
| Build stages, runtime, and test container | [Dockerfile](../pt2/Dockerfile) and [Compose configuration](../pt2/compose.yaml) |
| API and browser tests | [`pt2/tests/`](../pt2/tests/) and [`pt2/frontend/tests/`](../pt2/frontend/tests/) |

## Deployment and testing

The host provides Docker Engine, Compose, and a browser. Node.js builds the frontend. Python serves the compiled assets and API. The separate checks image runs unit tests, TypeScript checking, and Playwright against the built application. The v2 CI workflow runs the same command as a local checkout.

See the [run and check commands](../README.md#photo-triage-v2) and the [stack and deployment decision](decisions/0001-docker-packaged-web-app.md).

## Planned workflow

PhoneSync will continue to deliver Android photos and videos to LAN SMB storage. A v2 import will read completed transfers and the laptop's received-media folder. The app will keep review decisions and rejection history in inspectable files and publish keepers to flat yearly folders. The current foundation serves a starter page and a service status endpoint. Media storage will be connected when the workflow is implemented.

The exact review screens and keyboard interactions, publish experience, and migration from the Immich workflow remain open. Proxmox is a later deployment option. LAN access and delivery of the yearly folders back to the laptop will need their own design.
