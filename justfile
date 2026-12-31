# Photo Triage — Docker Compose shortcuts. Run from the repository root.

compose := "docker compose -f pt2/compose.yaml"
port := env_var_or_default("PT2_PORT", "8082")

# List available recipes
default:
    @just --list

# Build the app image
build:
    {{compose}} build app

# Start without rebuilding (offline, no pull)
run:
    {{compose}} up --no-build --pull never --wait
    @echo "App is up — open http://localhost:{{port}}/ in your browser"

# Stop and remove containers
stop:
    {{compose}} down

# Recreate the app container (e.g. after a host remount invisible inside the container)
recreate:
    {{compose}} up -d --force-recreate app

# Follow the app logs
logs:
    {{compose}} logs -f app

# Run the container checks (same as CI)
checks:
    {{compose}} run --build --rm checks

# Run a custom command in the checks container,
# e.g. just test python -m unittest discover -s tests -p 'test_publish.py' -v
test *args:
    {{compose}} run --build --rm checks {{args}}

# Check the running app's health endpoint
health:
    curl -fsS http://127.0.0.1:{{port}}/healthz
