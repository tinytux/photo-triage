#!/usr/bin/env bash
# Spins up an isolated Immich stack exposing exactly one year of the photo archive.
set -euo pipefail

TOOL_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
COMPOSE_FILE="${TOOL_DIR}/docker-compose.yml"
STACKS_DIR="${TOOL_DIR}/stacks"
MODEL_CACHE_VOLUME="immich-ml-model-cache"
DEFAULT_ARCHIVE_ROOT="/srv/media/sync"
IMMICH_VERSION_DEFAULT="v3.3.5"
HEALTH_TIMEOUT=180

# shellcheck source=lib/api.sh
source "${TOOL_DIR}/lib/api.sh"
# shellcheck source=lib/snapshot.sh
source "${TOOL_DIR}/lib/snapshot.sh"
# shellcheck source=lib/workflow.sh
source "${TOOL_DIR}/lib/workflow.sh"
# shellcheck source=lib/restore.sh
source "${TOOL_DIR}/lib/restore.sh"
# shellcheck source=lib/favorites.sh
source "${TOOL_DIR}/lib/favorites.sh"
# shellcheck source=lib/trash.sh
source "${TOOL_DIR}/lib/trash.sh"

usage() {
  cat <<EOF
Usage: $(basename "$0") [command] [year] [options]

Run without arguments in a terminal for the guided workflow.

Commands:
  guide [--root <path>]                  Choose a year and an action
  start <year> [--root <path>] [--open]   Start/resume; reuse an already healthy stack
  open <year>                           Open the running year's browser interface
  review <year> [--session|name]         Review all changes (or just this session)
  restore <year> [options] [-- paths...] Preview and restore selected files
  finish <year> [--yes] [--cleanup]       Preserve Trash, review, finish; optional cleanup
  rescan <year>                         Request a new external library scan
  sync-favorites <year>                 Save hearts as Favorite XMP tags
  stop <year>                           Stop containers, keep data for resuming
  stop-all                              Stop containers for every saved year stack
  down <year>                           Remove containers, keep data on disk
  status <year>                         Show container and workflow status
  logs <year> [service]                 Follow logs (Ctrl-C to exit)
  snapshot <year>                       Take an extra manual checkpoint of the year folder
  snapshots <year>                      List existing snapshots with sizes
  diff <year> [--baseline|snapshot_name] Show changes vs the latest, first, or named snapshot
  destroy <year> --yes                   Remove containers AND this stack's data (never touches the photo folder)

Options:
  --root <path>   Archive root containing year folders; remembered for future use.
                  Default: \$ARCHIVE_ROOT, remembered root, or ${DEFAULT_ARCHIVE_ROOT}.
  restore:       [--snapshot <name>] [--overwrite] [--yes] -- <relative_paths...>
                  Interactive restore can select checkpoints and files without arguments.

Start/guide use --root. Existing years retain their original archive paths.
Immich: http://localhost:<year> (login: admin@local / admin).
Immich can delete originals and write XMP sidecars. Keep an independent backup.
Finish with --cleanup to export favorites before removing stack data.
Finish moves Trash originals and sidecars to <year>/.deleted/ (excluded from scans).
Pause keeps Trash in place. Delete .deleted/ contents manually when ready.
Do not empty Immich Trash or permanently delete before finishing.
Direct destroy bypasses favorites export and Trash preservation; checkpoints stay.
EOF
}

stack_env_file() { echo "${STACKS_DIR}/$1/.env"; }

compose() {
  local year=$1; shift
  docker compose -p "immich-${year}" -f "$COMPOSE_FILE" --env-file "$(stack_env_file "$year")" "$@"
}

# Encode a literal path for Compose's double-quoted dotenv syntax.
dotenv_path() {
  [[ "$1" != *$'\n'* && "$1" != *$'\r'* && "$1" != *$'\t'* ]] || {
    echo "Error: paths containing newlines, carriage returns, or tabs are unsupported" >&2
    return 1
  }
  jq -cn --arg path "${1//\$/\$\$}" '$path'
}

stack_photo_path() {
  # Compose resolves legacy relative paths, dotenv quoting, and environment overrides.
  # Its rendered configuration escapes literal dollar signs for reuse as Compose YAML.
  compose "$1" config --format json | jq -er --arg target "/import/$1" '
    .services["immich-server"].volumes[]
    | select(.type == "bind" and .target == $target)
    | .source | strings | select(length > 0) | gsub("\\$\\$"; "$")'
}

require_year() {
  [[ "${1:-}" =~ ^[0-9]{4}$ ]] || { echo "Error: <year> must be a 4-digit year, got '${1:-}'" >&2; exit 1; }
}

ensure_env_file() {
  local year=$1 archive_root=$2
  local env_file; env_file=$(stack_env_file "$year")
  [[ -f "$env_file" ]] && return

  local photo_path="${3:-${archive_root}/${year}}"
  [[ -d "$photo_path" ]] || { echo "Error: '${photo_path}' does not exist" >&2; exit 1; }
  photo_path=$(realpath -e -- "$photo_path") || return
  local photo_value upload_value database_value
  photo_value=$(dotenv_path "$photo_path") || return
  upload_value=$(dotenv_path "${STACKS_DIR}/${year}/upload") || return
  database_value=$(dotenv_path "${STACKS_DIR}/${year}/pgdata") || return

  mkdir -p "${STACKS_DIR}/${year}/upload" "${STACKS_DIR}/${year}/pgdata" || return

  local env_contents
  env_contents=$(cat <<EOF
COMPOSE_PROJECT_NAME=immich-${year}
YEAR=${year}
WEB_PORT=${year}
IMMICH_VERSION=${IMMICH_VERSION:-$IMMICH_VERSION_DEFAULT}

DB_USERNAME=postgres
DB_PASSWORD=postgres
DB_DATABASE_NAME=immich

PHOTO_PATH=${photo_value}
UPLOAD_LOCATION=${upload_value}
DB_DATA_LOCATION=${database_value}

PUID=$(id -u)
PGID=$(id -g)
EOF
  ) || return
  atomic_write "$env_file" "$env_contents" || return
  echo "Created ${env_file}"
}

cmd_start() {
  start_year "$@" || {
    echo "Start failed. Fix the error above, then retry: ./photo-tirage.sh start $1" >&2
    echo "For server problems: ./photo-tirage.sh logs $1 immich-server" >&2
    return 1
  }
}

cmd_stop() {
  [[ -f "$(stack_env_file "$1")" ]] || { echo "No stack to pause for $1."; return 0; }
  compose "$1" stop
}
cmd_stop_all() {
  local env_file year found=0 failed=0
  for env_file in "${STACKS_DIR}"/[0-9][0-9][0-9][0-9]/.env; do
    [[ -f "$env_file" ]] || continue
    year=${env_file%/.env}
    year=${year##*/}
    found=1
    if ! with_year_lock "$year" cmd_stop "$year"; then
      failed=1
    fi
  done
  (( found )) || { echo "No saved year stacks to stop."; return 0; }
  (( ! failed ))
}
cmd_down() { compose "$1" down; }
cmd_status() {
  if [[ -f "$(stack_env_file "$1")" ]]; then compose "$1" ps || return; fi
  printf 'Workflow: %s\n' "$(year_state "$1")"
  if [[ $(stack_activity "$1") == active ]]; then show_import_status "http://localhost:$1" "$1"; fi
}
cmd_logs() { local year=$1; shift; compose "$year" logs -f "$@"; }

cmd_snapshot() {
  local year=$1 photo_path; photo_path=$(resolve_photo_path "$year") || return
  remember_year "$year" "$photo_path" || return
  take_snapshot "$year" "$photo_path"
}
cmd_snapshots() { list_snapshots "$1"; }
cmd_diff() {
  local year=$1 photo_path; photo_path=$(resolve_photo_path "$year") || return
  diff_against_snapshot "$year" "$photo_path" "${2:-}"
}

cmd_destroy() {
  local year=$1 confirm="${2:-}"
  [[ $# -eq 2 && "$confirm" == "--yes" ]] || { echo "Usage: destroy <year> --yes" >&2; return 1; }
  local photo_path; photo_path=$(resolve_photo_path "$year") || return
  archive_outside_storage "$year" "$photo_path" || return
  remember_year "$year" "$photo_path" || return
  compose "$year" down -v || return
  reclaim_database_directory "$year" || return
  rm -rf -- "${STACKS_DIR:?}/${year}" || return
  echo "Removed stack and local data for ${year} (photo folder untouched)."
}

main() {
  local command="${1:-}" max_args=''; shift || true
  case "$command" in
    ''|help|-h|--help|stop-all) max_args=0 ;;
    open|rescan|sync-favorites|stop|down|status|snapshot|snapshots) max_args=1 ;;
    review|diff|logs|destroy) max_args=2 ;;
  esac
  if [[ -n "$max_args" && $# -gt "$max_args" ]]; then
    echo "Unexpected arguments for '$command'. Run $(basename "$0") --help for usage." >&2
    return 1
  fi
  case "$command" in
    '') if is_interactive; then cmd_guide; else usage; fi ;;
    help|-h|--help) usage ;;
    guide) cmd_guide "$@" ;;
    stop-all) cmd_stop_all ;;
    start|restore|finish|rescan|snapshot|destroy|stop|down)
      require_year "${1:-}"; with_year_lock "$1" "cmd_${command}" "$@" ;;
    open) require_year "${1:-}"; cmd_open "$@" ;;
    sync-favorites) require_year "${1:-}"; with_year_lock "$1" cmd_sync_favorites "$1" ;;
    review) require_year "${1:-}"; cmd_review "$@" ;;
    status) require_year "${1:-}"; cmd_status "$1" ;;
    logs) require_year "${1:-}"; cmd_logs "$@" ;;
    snapshots) require_year "${1:-}"; cmd_snapshots "$1" ;;
    diff) require_year "${1:-}"; cmd_diff "$@" ;;
    *) usage; exit 1 ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
