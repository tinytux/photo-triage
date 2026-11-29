# Photo Triage v2

For work on v2, start with the [architecture overview](docs/architecture.md), the [accepted workflow requirements](docs/local-photo-triage-plan.md#accepted-review-interface), and the [stack and deployment decision](docs/decisions/0001-docker-packaged-web-app.md).

- Keep v2 in `pt2/` with its own Compose project and CI workflow. The existing Immich application uses the root CLI and Compose configuration.
- From the repository root, run `docker compose -f pt2/compose.yaml run --build --rm checks` to verify changes. Keep the build and checks runnable with Docker Engine and Compose on the host.
- Use synthetic or disposable media for tests. As media features are added, keep imports read-only, keep photos and decisions on the laptop or LAN, and preserve rejection history across retries and upgrades.
- Update the architecture overview and any affected decision record in the same change when architectural boundaries or deployment commands change. Record newly agreed workflow requirements in the review workflow plan and keep its implementation status current.
