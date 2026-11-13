#!/usr/bin/env bash
# Guided workflow and persistent state. Paths are JSON data, never sourced as shell.

is_interactive() { [[ -t 0 && -t 1 ]]; }
workflow_file() { printf '%s/%s/.workflow.json\n' "$SNAPSHOTS_ROOT" "$1"; }

atomic_write() (
  local file=$1 value=$2 pending
  mkdir -p -- "$(dirname -- "$file")" || return
  pending=$(mktemp "${file}.XXXXXX") || return
  trap 'rm -f -- "$pending"' EXIT
  trap 'exit 1' HUP INT TERM
  printf '%s\n' "$value" > "$pending" || return
  mv -f -- "$pending" "$file"
)

archive_root() {
  if [[ -n ${ARCHIVE_ROOT:-} ]]; then printf '%s\n' "$ARCHIVE_ROOT"
  elif [[ -f "${TOOL_DIR}/.photo-triage.json" ]]; then
    jq -er '.archiveRoot | strings | select(length > 0)' "${TOOL_DIR}/.photo-triage.json"
  else printf '%s\n' "$DEFAULT_ARCHIVE_ROOT"; fi
}

remember_root() {
  local root value
  root=$(realpath -e -- "$1") || return
  value=$(jq -cn --arg root "$root" '{archiveRoot:$root}') || return
  atomic_write "${TOOL_DIR}/.photo-triage.json" "$value"
}

year_metadata() {
  local file; file=$(workflow_file "$1")
  if [[ -f "$file" ]]; then
    jq -ce 'select(type == "object" and (.photoPath | type == "string"))' "$file"
  else printf '{}\n'; fi
}

remember_year() {
  local year=$1 path=$2 finished=${3:-} state existing
  state=$(year_metadata "$year") || { echo "Cannot read saved state for $year." >&2; return 1; }
  existing=$(jq -r '.photoPath // empty' <<< "$state") || return
  [[ -z "$existing" || "$existing" == "$path" ]] || {
    echo "Year $year already belongs to '$existing'; refusing to mix archives in its snapshots." >&2
    return 1
  }
  state=$(jq -c --arg path "$path" --arg finished "$finished" '
    .photoPath=$path | .finished=(if $finished == "" then (.finished // false) else $finished == "true" end)
  ' <<< "$state") || return
  atomic_write "$(workflow_file "$year")" "$state"
}

resolve_photo_path() {
  local year=$1 state saved actual
  state=$(year_metadata "$year") || return
  saved=$(jq -r '.photoPath // empty' <<< "$state") || return
  if [[ -f "$(stack_env_file "$year")" ]]; then
    actual=$(stack_photo_path "$year") || return
    [[ -z "$saved" || "$saved" == "$actual" ]] || {
      echo "Archive path for $year differs from retained snapshot metadata; check the stack configuration." >&2
      return 1
    }
    printf '%s\n' "$actual"
  elif [[ -n "$saved" ]]; then printf '%s\n' "$saved"
  else
    echo "No saved archive path for $year. Run: ./photo-triage.sh start $year --root <archive_root>" >&2
    return 1
  fi
}

require_tools() {
  local tool missing=0
  for tool in "$@"; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      echo "Missing required tool: $tool. Install it, then retry." >&2
      missing=1
    fi
  done
  [[ "$missing" == 0 ]]
}

require_docker() {
  require_tools docker || return
  docker compose version >/dev/null 2>&1 || { echo "Docker Compose is unavailable. Install the Compose plugin." >&2; return 1; }
  docker info >/dev/null 2>&1 || { echo "Cannot reach Docker. Start Docker and check your user permissions." >&2; return 1; }
}

stack_containers() {
  compose "$1" ps --all --format json | jq -sce '
    [.[] | if type == "array" then .[] else . end] |
    select(all(.[]; type == "object" and (.Service | type == "string") and
      (.State | IN("running", "restarting", "paused", "removing", "created", "exited", "dead"))))'
}

stack_activity() {
  local containers
  [[ -f "$(stack_env_file "$1")" ]] || { echo inactive; return; }
  if ! containers=$(stack_containers "$1" 2>/dev/null); then echo unavailable; return; fi
  if jq -e 'any(.[]; .State | IN("running", "restarting", "paused", "removing"))' <<< "$containers" >/dev/null; then
    echo active
  else echo inactive; fi
}

stack_healthy() {
  local containers
  containers=$(stack_containers "$1") || return
  jq -e '
    ["immich-server", "immich-machine-learning", "redis", "database"] as $services |
    all($services[]; . as $service | any($containers[];
      .Service == $service and .State == "running" and (.Health == "healthy" or (.Health // "") == "")))
  ' --argjson containers "$containers" <<< '{}' >/dev/null
}

assert_paused() {
  local activity; activity=$(stack_activity "$1") || return
  case "$activity" in
    inactive) return 0 ;;
    active) echo "Pause $1 before restoring: ./photo-triage.sh stop $1" >&2 ;;
    *) echo "Cannot verify that $1 is paused. Check Docker before restoring." >&2 ;;
  esac
  return 1
}

with_year_lock() (
  local year=$1 PHOTO_TRIAGE_LOCK_FD; shift
  require_tools flock || return
  mkdir -p -- "${SNAPSHOTS_ROOT}/${year}" || return
  exec {PHOTO_TRIAGE_LOCK_FD}>"${SNAPSHOTS_ROOT}/${year}/.workflow.lock" || return
  if ! flock -n "$PHOTO_TRIAGE_LOCK_FD"; then
    echo "Another operation is working on $year. Wait for it to finish, then retry." >&2
    return 1
  fi
  "$@"
)

writable_location() {
  local path=$1
  while [[ ! -e "$path" && ! -L "$path" ]]; do path=$(dirname -- "$path"); done
  [[ -d "$path" && -w "$path" && -x "$path" ]] || {
    echo "Storage is not writable: $path. Check its ownership and permissions." >&2
    return 1
  }
}

port_in_use() {
  local year=$1 hex table address state _unused
  printf -v hex '%04X' "$((10#$year))"
  # Linux is the supported host. Include IPv6 wildcard listeners and IPv4 loopback.
  for table in /proc/net/tcp /proc/net/tcp6; do
    [[ -r "$table" ]] || continue
    while read -r _unused address _unused state _unused; do
      [[ "$state" == 0A && "${address##*:}" == "$hex" ]] || continue
      case "${address%:*}" in
        00000000|0100007F|00000000000000000000000000000000|0000000000000000FFFF00000100007F) return 0 ;;
      esac
    done < "$table"
  done
  return 1
}

stack_owns_port() {
  local year=$1 containers
  containers=$(stack_containers "$year") || return
  jq -e --argjson port "$((10#$year))" 'any(.[];
    .Service == "immich-server" and (.State | IN("running", "restarting")) and
    any(.Publishers[]?; .PublishedPort == $port and .TargetPort == 2283 and .Protocol == "tcp"))' \
    <<< "$containers" >/dev/null
}

preflight_start() {
  local year=$1 path=$2 location available
  require_tools jq curl rsync flock realpath find cp mv mktemp du df readlink sort date || return
  require_docker || return
  [[ -d "$path" && -r "$path" && -w "$path" && -x "$path" ]] || {
    echo "Archive folder '$path' must exist and be readable and writable." >&2; return 1;
  }
  [[ $((10#$year)) -gt 0 ]] || { echo "Year $year cannot be used as a web port." >&2; return 1; }
  archive_outside_storage "$year" "$path" || return
  for location in "$TOOL_DIR" "$STACKS_DIR/$year" "$STACKS_DIR/$year/upload" "$SNAPSHOTS_ROOT/$year"; do
    writable_location "$location" || return
  done
  # PostgreSQL owns existing data directories, often mode 0700 under its own
  # UID. Docker can mount those even when this host user cannot inspect them.
  if [[ -e "$STACKS_DIR/$year/pgdata" || -L "$STACKS_DIR/$year/pgdata" ]]; then
    [[ -d "$STACKS_DIR/$year/pgdata" && ! -L "$STACKS_DIR/$year/pgdata" ]] || {
      echo 'The database storage path must be a directory, not a symlink.' >&2; return 1;
    }
  else writable_location "$STACKS_DIR/$year/pgdata" || return; fi
  if port_in_use "$year" && ! stack_owns_port "$year"; then
    echo "Port $((10#$year)) is already in use. Stop the other service, then retry." >&2; return 1
  fi
  available=$(df -B1 --output=avail -- "$SNAPSHOTS_ROOT" 2>/dev/null | tail -n1) || {
    available=$(df -B1 --output=avail -- "$TOOL_DIR" | tail -n1) || return
  }
  [[ "$available" =~ [1-9] ]] || { echo "Snapshot storage has no free space. Free some space, then retry." >&2; return 1; }
}

start_year() {
  local year=$1 root='' root_explicit=0 browser=0 path saved base_url="http://localhost:$1"
  shift
  require_tools jq realpath || return
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --root) [[ $# -ge 2 && -n "$2" ]] || { echo "--root requires a path." >&2; return 1; }; root=$2; root_explicit=1; shift 2 ;;
      --open) browser=1; shift ;;
      *) echo "Unknown start option: $1" >&2; return 1 ;;
    esac
  done
  assert_no_pending_trash "$year" || return
  if [[ "$root_explicit" == 0 ]]; then root=$(archive_root) || return; fi
  if [[ -f "$(stack_env_file "$year")" || -f "$(workflow_file "$year")" ]]; then
    path=$(resolve_photo_path "$year") || return
    if [[ "$root_explicit" == 1 ]]; then
      saved=$(realpath -e -- "$root/$year") || return
      [[ "$saved" == "$path" ]] || {
        echo "Year $year uses '$path'. Omit --root or use its original archive root." >&2; return 1;
      }
    else root=$(dirname -- "$path"); fi
  else path=$(realpath -e -- "$root/$year") || return; fi

  echo "Checking prerequisites for $year..."
  preflight_start "$year" "$path" || return
  # Verify remotely as well as checking container health. A partially configured
  # running stack must retry setup rather than being mistaken for a ready session.
  if [[ -f "$STACKS_DIR/$year/.configured" ]] && stack_healthy "$year" && verified_library "$base_url" "$year" >/dev/null 2>&1; then
    echo "Reusing the running $year session."
  else
    case "$(stack_activity "$year")" in
      active)
        echo 'Pausing the incomplete session before saving a checkpoint...'
        compose "$year" stop || return
        assert_paused "$year" || return ;;
      unavailable) echo 'Cannot inspect the existing stack. Check Docker and its configuration.' >&2; return 1 ;;
    esac
    ensure_env_file "$year" "$(dirname -- "$path")" "$path" || return
    remember_year "$year" "$path" || return
    echo "Saving a checkpoint before starting (the first copy can take a while)..."
    take_snapshot "$year" "$path" || return
    docker volume inspect "$MODEL_CACHE_VOLUME" >/dev/null 2>&1 || docker volume create "$MODEL_CACHE_VOLUME" >/dev/null || return
    echo "Starting Immich containers..."
    rm -f -- "$STACKS_DIR/$year/.configured" || return
    compose "$year" up -d || return
    echo "Waiting for the server..."
    wait_for_server "$base_url" "$HEALTH_TIMEOUT" || return
    echo "Configuring the library and requesting an import scan..."
    configure_immich "$base_url" "$year" || return
    touch "$STACKS_DIR/$year/.configured" || return
  fi
  ensure_year_safety "$year" || return
  refresh_sync_metadata "$year" || return
  sync_favorites "$year" restore || return
  remember_year "$year" "$path" false || return
  if [[ "$root_explicit" == 1 || ! -f "$TOOL_DIR/.photo-triage.json" ]]; then remember_root "$root" || return; fi
  printf '\nServer ready for %s\n  URL: %s\n  Login: %s (%s)\n  Archive: %s\n' "$year" "$(web_url "$year")" "$ADMIN_EMAIL" \
    "$(if [[ "$ADMIN_PASSWORD" == admin ]]; then printf 'password: admin'; else printf 'configured password'; fi)" "$path"
  show_import_status "$base_url" "$year"
  if [[ "$browser" == 1 ]]; then open_browser "$(web_url "$year")"; fi
}

archive_outside_storage() {
  local year=$1 path=$2 storage
  # Existing Compose mounts may use symlinks; compare their actual locations.
  path=$(realpath -m -- "$path") || return
  for storage in "$STACKS_DIR/$year" "$SNAPSHOTS_ROOT"; do
    storage=$(realpath -m -- "$storage") || return
    if [[ "${path%/}/" == "${storage%/}/"* || "${storage%/}/" == "${path%/}/"* ]]; then
      echo "Archive '$path' overlaps stack or snapshot storage '$storage'. Choose a separate archive folder." >&2
      return 1
    fi
  done
}

reclaim_database_directory() {
  local year=$1 expected actual status=0
  expected=$(realpath -m -- "$STACKS_DIR/$year/pgdata") || return
  [[ -d "$expected" ]] || return 0
  [[ -r "$expected" && -w "$expected" && -x "$expected" ]] && return 0
  # Only reclaim the conventional stack directory, never an overridden bind
  # mount somewhere else. The helper uses this stack's pinned database image.
  actual=$(compose "$year" config --format json | jq -er '
    .services.database.volumes[] | select(.type == "bind" and .target == "/var/lib/postgresql/data") |
    .source | strings | gsub("\\$\\$"; "$")') || return
  actual=$(realpath -m -- "$actual") || return
  [[ "$actual" == "$expected" && ! -L "$STACKS_DIR/$year/pgdata" ]] || {
    echo 'Database storage differs from the stack directory; refusing automatic ownership recovery.' >&2; return 1;
  }
  echo 'Reclaiming the stopped stack database directory for cleanup...'
  compose "$year" run -T --rm --no-deps --user 0 --entrypoint /bin/sh database \
    -c 'chown -hR "$1:$2" /var/lib/postgresql/data' sh "$(id -u)" "$(id -g)" || status=$?
  # Compose run may recreate the project network after down.
  compose "$year" down -v || return
  return "$status"
}

open_browser() (
  local url=$1
  # Desktop browser processes can outlive the command. They must not inherit
  # the session lock and prevent the user from pausing or finishing the year.
  if [[ -n ${PHOTO_TRIAGE_LOCK_FD:-} ]]; then exec {PHOTO_TRIAGE_LOCK_FD}>&-; fi
  if command -v xdg-open >/dev/null 2>&1 && xdg-open "$url" >/dev/null 2>&1; then return; fi
  if command -v open >/dev/null 2>&1 && open "$url" >/dev/null 2>&1; then return; fi
  printf 'Open this address in your browser: %s\n' "$url"
)

cmd_open() {
  [[ $(stack_activity "$1") == active ]] || { echo "Start the year first: ./photo-triage.sh start $1" >&2; return 1; }
  open_browser "$(web_url "$1")"
}

cmd_rescan() {
  local year=$1 base_url="http://localhost:$1" library token
  [[ $(stack_activity "$year") == active ]] || { echo "Start $year before requesting a scan." >&2; return 1; }
  ensure_year_safety "$year" || return
  token=$(login_token "$base_url") || return
  library=$(find_library "$base_url" "$token" "$year") || return
  trigger_scan "$base_url" "$token" "$library" || return
  echo "Import scan queued. Photos will appear as processing progresses."
  show_import_status "$base_url" "$year"
}

confirm() {
  local answer
  is_interactive || return 1
  read -r -p "$1 [y/N] " answer || return 1
  [[ "$answer" == y || "$answer" == Y || "$answer" == yes ]]
}

cmd_finish() (
  local year=$1 yes=0 cleanup=0 path work plan pending
  shift
  while [[ $# -gt 0 ]]; do
    case "$1" in --yes) yes=1 ;; --cleanup) cleanup=1 ;; *) echo "Unknown finish option: $1" >&2; return 1 ;; esac
    shift
  done
  [[ "$yes" == 1 ]] || is_interactive || { echo "Noninteractive finish requires --yes (and --cleanup to remove stack data)." >&2; return 1; }
  path=$(resolve_photo_path "$year") || return
  work=$(mktemp -d) || return
  trap 'rm -rf -- "$work"' EXIT
  trap 'exit 1' HUP INT TERM
  plan=$work/trash.json
  pending=$(pending_trash_manifest "$year") || return
  if [[ -n "$pending" ]]; then
    echo 'Resuming the interrupted Trash move; keeping Immich stopped.'
    cp -- "$pending" "$plan" || return
  elif [[ -f "$(stack_env_file "$year")" ]]; then
    echo "Saving favorites, collecting Trash and pausing $year before the final review..."
    finish_favorites "$year" "$plan" || return
  else
    jq -cn --arg root "$path" '{version:1,photoPath:$root,complete:false,entries:[]}' > "$plan" || return
  fi
  assert_paused "$year" || return
  validate_trash_manifest "$plan" "$path" || return
  cmd_review "$year" || return
  preview_trash_plan "$plan" || return
  if [[ "$yes" == 0 ]]; then
    if confirm "Restore files before finishing?"; then
      cmd_restore "$year" || return
      cmd_review "$year" || return
    fi
    confirm "Preserve Trash in .deleted/ and mark $year finished?" || { echo "Finish cancelled; the year remains paused."; return 0; }
  fi
  if [[ "$cleanup" == 1 ]]; then
    echo "Cleanup removes this year's Immich database, thumbnails and other stack data. Archive files and snapshots stay."
    if [[ "$yes" == 0 ]] && ! confirm "Remove the temporary Immich data?"; then cleanup=0; fi
  elif [[ "$yes" == 0 && -f "$(stack_env_file "$year")" ]]; then
    echo "Optional cleanup removes the Immich database, thumbnails and other stack data; archive files and snapshots stay."
    if confirm "Remove temporary Immich data?"; then cleanup=1; fi
  fi
  # Save the archive mapping before removing disposable configuration, but do not
  # mark completion until the requested cleanup has succeeded.
  remember_year "$year" "$path" || return
  apply_trash_plan "$year" "$path" "$plan" "$pending" || {
    echo "Trash preservation failed; stack data is retained. Retry: ./photo-triage.sh finish $year" >&2
    return 1
  }
  if jq -e '.entries | length > 0' "$plan" >/dev/null; then
    cmd_review "$year" || return
    echo 'Files preserved from Immich Trash (listed separately from file differences):'
    preview_trash_plan "$plan" || return
  fi
  if [[ "$cleanup" == 1 && -f "$(stack_env_file "$year")" ]]; then cmd_destroy "$year" --yes || return; fi
  remember_year "$year" "$path" true || return
  echo "$year is finished. Archive files and checkpoints are retained."
)

discover_years() {
  local root path
  root=$(archive_root) || return
  {
    for path in "$root"/[0-9][0-9][0-9][0-9]; do
      [[ -d "$path" ]] && printf '%s\n' "${path##*/}"
    done
    for path in "$STACKS_DIR"/[0-9][0-9][0-9][0-9]; do
      [[ -f "$path/.env" ]] && printf '%s\n' "${path##*/}"
    done
    for path in "$SNAPSHOTS_ROOT"/[0-9][0-9][0-9][0-9]; do
      [[ -d "$path" ]] || continue
      if [[ -f "$path/.workflow.json" || -n $(first_snapshot "${path##*/}") ]]; then printf '%s\n' "${path##*/}"; fi
    done
  } | LC_ALL=C sort -u
}

year_state() {
  local year=$1 path activity state
  state=$(year_metadata "$year" 2>/dev/null) || { echo Unavailable; return; }
  if [[ -f "$(stack_env_file "$year")" || -n $(jq -r '.photoPath // empty' <<< "$state") ]]; then
    path=$(resolve_photo_path "$year" 2>/dev/null) || { echo Unavailable; return; }
  else path="$(archive_root)/$year"; fi
  [[ -d "$path" && -r "$path" && -x "$path" ]] || { echo Unavailable; return; }
  activity=$(stack_activity "$year")
  case "$activity" in active) echo Running; return ;; unavailable) echo Unavailable; return ;; esac
  if jq -e '.finished == true' <<< "$state" >/dev/null; then echo Finished
  elif [[ -f "$(stack_env_file "$year")" || -n $(first_snapshot "$year") ]]; then echo Paused
  else echo New; fi
}

choose_number() {
  local prompt=$1 maximum=$2 answer
  while true; do
    read -r -p "$prompt" answer || return 1
    if [[ "$answer" =~ ^[0-9]{1,5}$ ]] && (( 10#$answer <= maximum )); then
      CHOICE_INDEX=$((10#$answer)); return 0
    fi
    echo "Enter a number from 0 to $maximum."
  done
}

guide_action() {
  local year=$1 action=$2
  case "$action" in
    1) with_year_lock "$year" cmd_start "$year" --open ;;
    2) cmd_open "$year" ;;
    3) with_year_lock "$year" cmd_stop "$year" ;;
    4)
      echo '1) All changes since you began this year  2) This session  0) Back'
      choose_number 'Compare: ' 2 || return
      case "$CHOICE_INDEX" in 1) cmd_review "$year" ;; 2) cmd_review "$year" --session ;; esac ;;
    5) with_year_lock "$year" cmd_restore "$year" ;;
    6) with_year_lock "$year" cmd_finish "$year" ;;
    7)
      echo '1) Take checkpoint  2) List checkpoints  3) Rescan  4) Follow server logs (Ctrl-C to exit)  5) Sync favorites  0) Back'
      choose_number 'Advanced action: ' 5 || return
      case "$CHOICE_INDEX" in
        1) with_year_lock "$year" cmd_snapshot "$year" ;;
        2) cmd_snapshots "$year" ;;
        3) with_year_lock "$year" cmd_rescan "$year" ;;
        4) cmd_logs "$year" immich-server ;;
        5) with_year_lock "$year" cmd_sync_favorites "$year" ;;
      esac ;;
    8) cmd_status "$year" ;;
  esac
}

cmd_guide() {
  local root selected=0 year
  local -a years=()
  is_interactive || { echo "The guide needs a terminal. Use --help for explicit commands." >&2; return 1; }
  require_tools jq realpath || return
  if [[ $# -gt 0 ]]; then
    [[ $# == 2 && "$1" == --root && -n "$2" ]] || { echo "Usage: guide [--root <path>]" >&2; return 1; }
    root=$2; selected=1
  else
    root=$(archive_root) || { echo 'Cannot read the remembered root. Use guide --root <path> to choose it again.' >&2; return 1; }
  fi
  local root_ready=0
  while true; do
    printf '\n%s\n' '1) Review photos' '2) Publish and recover' '3) Manage the installation' '0) Exit'
    choose_number 'Workflow: ' 3 || return 0
    [[ "$CHOICE_INDEX" != 0 ]] || return 0
    local workflow=$CHOICE_INDEX
    if [[ "$root_ready" == 0 ]]; then
      if [[ "$selected" == 0 && ! -f "$TOOL_DIR/.photo-triage.json" && -z ${ARCHIVE_ROOT:-} ]]; then
        read -r -p "Archive root [$root]: " year || return
        root=${year:-$root}; selected=1
      fi
      if [[ -d "$root" && -r "$root" && -x "$root" ]]; then
        if [[ "$selected" == 1 || ! -f "$TOOL_DIR/.photo-triage.json" ]]; then remember_root "$root" || return; fi
      elif [[ "$selected" == 1 ]]; then
        echo "Archive root is unavailable: $root" >&2; return 1
      else
        echo "Archive root is unavailable: $root. Showing retained years; check the archive mount." >&2
      fi
      # Explicit and remembered roots take precedence within this guide.
      local ARCHIVE_ROOT=$root
      root_ready=1
    fi
    while true; do
      mapfile -t years < <(discover_years)
      printf '\nChoose a year:\n'
      for year in "${!years[@]}"; do printf '%s) %s — %s\n' "$((year + 1))" "${years[$year]}" "$(year_state "${years[$year]}")"; done
      echo '0) Back'
      [[ ${#years[@]} -gt 0 ]] || { echo "No four-digit year folders found in $root."; break; }
      choose_number 'Year: ' "${#years[@]}" || return 0
      [[ "$CHOICE_INDEX" != 0 ]] || break
      year=${years[$((CHOICE_INDEX - 1))]}
      while true; do
        printf '\n%s — %s\n' "$year" "$(year_state "$year")"
        case "$workflow" in
          1) printf '%s\n' '1) Start/Resume' '2) Open browser' '3) Pause' '0) Back';;
          2) printf '%s\n' '1) Finish year' '2) Review changes' '3) Restore files' '0) Back';;
          3) printf '%s\n' '1) Inspect year' '2) Pause' '3) Advanced' '0) Back';;
        esac
        local selection
        choose_number 'Action: ' 3 || return 0
        selection=$CHOICE_INDEX
        [[ "$selection" != 0 ]] || break
        case "$workflow:$selection" in
          1:1) selection=1;; 1:2) selection=2;; 1:3|3:2) selection=3;;
          2:1) selection=6;; 2:2) selection=4;; 2:3) selection=5;; 3:1) selection=8;; 3:3) selection=7;;
        esac
        if guide_action "$year" "$selection"; then :; else echo 'Action failed; see the message above.' >&2; fi
      done
    done
  done
}
