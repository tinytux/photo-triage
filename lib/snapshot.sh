#!/usr/bin/env bash
# Snapshot + diff helpers so a year's folder can be checked against its state before Immich touched it.
set -euo pipefail

SNAPSHOTS_ROOT="${TOOL_DIR}/snapshots"

snapshots_dir_for() { echo "${SNAPSHOTS_ROOT}/$1"; }

# completed_snapshots <year> - chronological paths; excludes staging directories.
# Timestamp-only names from older versions remain supported.
completed_snapshots() {
  local dir; dir=$(snapshots_dir_for "$1")
  [[ -d "$dir" ]] || return 0
  find "$dir" -regextype posix-extended -mindepth 1 -maxdepth 1 -type d \
    -regex '.*/[0-9]{8}-[0-9]{6}(-[0-9]{6})?' | LC_ALL=C sort
}

latest_snapshot() { completed_snapshots "$1" | tail -n1; }
first_snapshot() { completed_snapshots "$1" | sed -n '1p'; }

# take_snapshot <year> <photo_path>
# Creates a new timestamped snapshot, hardlinked against the previous one when possible.
take_snapshot() (
  local year=$1 photo_path=$2
  archive_outside_storage "$year" "$photo_path" || return
  local dir; dir=$(snapshots_dir_for "$year")
  mkdir -p "$dir" || return
  local lock_fd
  exec {lock_fd}>"${dir}/.lock" || return
  flock -x "$lock_fd" || return

  local ts; ts=$(date +%Y%m%d-%H%M%S)
  local target="${dir}/${ts}"
  local sequence=0
  while [[ -e "$target" || -L "$target" ]]; do
    sequence=$((sequence + 1))
    printf -v target '%s/%s-%06d' "$dir" "$ts" "$sequence"
  done
  local previous; previous=$(latest_snapshot "$year") || return
  local pending; pending=$(mktemp -d "${dir}/.pending-${ts}.XXXXXX") || return
  trap 'rm -rf -- "$pending"' EXIT
  trap 'exit 1' HUP INT TERM

  if [[ -n "$previous" ]]; then
    # Metadata-preserving editors can change bytes without changing size/mtime.
    # Verify content before reusing an older checkpoint's inode.
    rsync -aHc --link-dest="$previous" "${photo_path}/" "${pending}/" || return
  else
    rsync -aH "${photo_path}/" "${pending}/" || return
  fi
  mv -T -- "$pending" "$target" || return
  echo "$target"
)

select_snapshot() {
  local year=$1 snapshot_name=${2:-}
  local dir; dir=$(snapshots_dir_for "$year")
  local snapshot

  if [[ "$snapshot_name" == "--baseline" ]]; then
    snapshot=$(first_snapshot "$year") || return
  elif [[ -n "$snapshot_name" ]]; then
    [[ "$snapshot_name" =~ ^[0-9]{8}-[0-9]{6}(-[0-9]{6})?$ ]] || {
      echo "Invalid snapshot name: ${snapshot_name}" >&2; return 1;
    }
    snapshot="${dir}/${snapshot_name}"
    [[ -d "$snapshot" ]] || { echo "No such snapshot: ${snapshot}" >&2; return 1; }
  else
    snapshot=$(latest_snapshot "$year") || return
  fi
  [[ -n "$snapshot" ]] || { echo "No snapshots for ${year} yet. Run: photo-tirage.sh snapshot ${year}" >&2; return 1; }
  [[ ! -L "$snapshot" && -d "$snapshot" ]] || { echo "Checkpoint is unavailable: $snapshot" >&2; return 1; }
  # The storage root may itself point to another disk. Resolve it here while
  # still refusing symlink checkpoints and symlinks within restored file paths.
  realpath -e -- "$snapshot"
}

# Keep the original diff interface and latest-checkpoint default for scripts.
diff_against_snapshot() {
  local year=$1 photo_path=$2 snapshot_name="${3:-}" snapshot
  snapshot=$(select_snapshot "$year" "$snapshot_name") || return

  echo "Comparing live folder against snapshot: ${snapshot}"
  echo

  local raw; raw=$(rsync -aHnc -i --delete -- "${photo_path}/" "${snapshot}/") || return

  local deleted added modified
  deleted=$(grep '^\*deleting' <<<"$raw" || true)
  added=$(grep -E '^>f\+{9}' <<<"$raw" || true)
  modified=$(grep -E '^>f' <<<"$raw" | grep -vE '^>f\+{9}' || true)

  echo "### DELETED from the live folder (present in snapshot, gone now - restore from backup if unwanted) ###"
  [[ -n "$deleted" ]] && sed 's/^\*deleting *//' <<<"$deleted" || echo "  (none)"
  echo
  echo "### MODIFIED since snapshot ###"
  [[ -n "$modified" ]] && sed -E 's/^>f[^ ]* *//' <<<"$modified" || echo "  (none)"
  echo
  echo "### ADDED since snapshot (e.g. new .xmp sidecars) ###"
  [[ -n "$added" ]] && sed -E 's/^>f[^ ]* *//' <<<"$added" || echo "  (none)"
}

# rsync escapes non-printable bytes and ambiguous backslashes as \#ooo.
# Decode once, without treating literal backslashes as printf directives.
decode_rsync_name() {
  local remaining=$1 prefix octet character
  DECODED_NAME=''
  while [[ "$remaining" == *'\#'* ]]; do
    prefix=${remaining%%'\#'*}
    DECODED_NAME+=$prefix
    remaining=${remaining#*'\#'}
    octet=${remaining:0:3}
    if [[ "$octet" =~ ^[0-7]{3}$ ]]; then
      printf -v character '%b' "\\$octet"
      DECODED_NAME+=$character
      remaining=${remaining:3}
    else DECODED_NAME+='\#'; fi
  done
  DECODED_NAME+=$remaining
}

# Fill arrays in the caller's shell, preserving filenames containing newlines.
# Checksums also catch edits which retained the original size and timestamp.
collect_changes() {
  local photo_path=$1 snapshot=$2 raw line item name
  DELETED_FILES=() MODIFIED_FILES=() ADDED_FILES=()
  [[ -d "$photo_path" && -r "$photo_path" && -x "$photo_path" ]] || {
    echo "Archive folder is unavailable: $photo_path" >&2; return 1;
  }
  raw=$(LC_ALL=C rsync -aHnc --delete --out-format='%i %n' -- "${photo_path}/" "${snapshot}/") || return
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    item=${line:0:11}
    name=${line:12}
    [[ "$name" != */ ]] || continue
    decode_rsync_name "$name"
    if [[ "$item" == '*deleting  ' ]]; then
      DELETED_FILES+=("$DECODED_NAME")
    elif [[ "${item:1:1}" == f || "${item:1:1}" == L ]]; then
      if [[ "${item:2}" == '+++++++++' ]]; then ADDED_FILES+=("$DECODED_NAME")
      else MODIFIED_FILES+=("$DECODED_NAME"); fi
    fi
  done <<< "$raw"
}

print_file_list() {
  local title=$1 path; shift
  printf '\n%s (%s):\n' "$title" "$#"
  if [[ $# == 0 ]]; then echo '  (none)'; fi
  for path in "$@"; do printf '  %q\n' "$path"; done
}

cmd_review() {
  local year=$1 selection=${2:---baseline} path snapshot
  [[ $# -le 2 ]] || { echo 'Usage: review <year> [--session|snapshot_name]' >&2; return 1; }
  [[ "$selection" != --session ]] || selection=''
  path=$(resolve_photo_path "$year") || return
  snapshot=$(select_snapshot "$year" "$selection") || return
  collect_changes "$path" "$snapshot" || return
  if [[ "$selection" == --baseline ]]; then echo "Changes since you began $year (earliest retained checkpoint):"
  elif [[ -z "$selection" ]]; then echo "Changes this session for $year (latest checkpoint):"
  else echo "Changes for $year since $selection:"; fi
  printf 'Checkpoint: %s\nDeleted: %s | Modified: %s | Added: %s\n' "${snapshot##*/}" "${#DELETED_FILES[@]}" "${#MODIFIED_FILES[@]}" "${#ADDED_FILES[@]}"
  print_file_list 'Deleted from the archive' "${DELETED_FILES[@]}"
  print_file_list 'Modified in the archive' "${MODIFIED_FILES[@]}"
  print_file_list 'Added to the archive' "${ADDED_FILES[@]}"
}

# list_snapshots <year>
list_snapshots() {
  local -a snapshots
  mapfile -t snapshots < <(completed_snapshots "$1")
  [[ ${#snapshots[@]} -gt 0 ]] || { echo "No snapshots for $1 yet."; return 0; }
  du -sh -- "${snapshots[@]}"
}
