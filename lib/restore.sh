#!/usr/bin/env bash
# Selective recovery. Checkpoints are immutable inputs; published files never
# share an inode with a checkpoint, even when the checkpoint itself uses links.

safe_restore_path() {
  local base=$1 relative=$2 remaining component cursor=$1 canonical
  [[ -n "$relative" && "$relative" != /* && "$relative" != */ && "$relative" != *//* ]] || {
    printf 'Expected a relative file path: %q\n' "$relative" >&2; return 1;
  }
  case "/$relative/" in */../*|*/./*) echo 'Traversal and dot components are not allowed.' >&2; return 1 ;; esac
  [[ -d "$base" && ! -L "$base" ]] || { echo "Recovery base is unavailable or a symlink: $base" >&2; return 1; }
  canonical=$(realpath -e -- "$base") || return
  [[ "$canonical" == "$base" ]] || { echo "Recovery base has a symlink ancestor: $base" >&2; return 1; }
  remaining=$relative
  while true; do
    component=${remaining%%/*}
    cursor+="/$component"
    [[ ! -L "$cursor" ]] || { printf 'Recovery refuses symlinks: %q\n' "$cursor" >&2; return 1; }
    [[ "$remaining" == */* ]] || break
    [[ ! -e "$cursor" || -d "$cursor" ]] || { printf 'Parent is not a directory: %q\n' "$cursor" >&2; return 1; }
    remaining=${remaining#*/}
  done
}

cmd_restore() (
  local year=$1 selection=--baseline overwrite=0 yes=0 explicit_paths=0 path snapshot relative existing=0
  local answer index pending='' parent checkpoint old duplicate
  local -a paths=() checkpoints=() candidates=() indices=() unique=()
  shift
  trap 'if [[ -n "$pending" ]]; then rm -f -- "$pending"; fi' EXIT
  trap 'exit 1' HUP INT TERM
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --snapshot)
        [[ $# -ge 2 && -n "$2" ]] || { echo '--snapshot requires a checkpoint name.' >&2; return 1; }
        selection=$2; shift 2 ;;
      --overwrite) overwrite=1; shift ;;
      --yes) yes=1; shift ;;
      --) shift; paths=("$@"); explicit_paths=1; break ;;
      *) echo "Unknown restore option: $1. Put file paths after --." >&2; return 1 ;;
    esac
  done
  require_tools jq rsync realpath cp mv ln mktemp || return
  path=$(resolve_photo_path "$year") || return
  [[ -d "$path" && -w "$path" && -x "$path" ]] || { echo "Archive folder is unavailable or not writable: $path" >&2; return 1; }
  assert_paused "$year" || return
  if [[ "$explicit_paths" == 0 ]]; then
    is_interactive || { echo 'Noninteractive restore requires --yes and explicit paths after --.' >&2; return 1; }
    mapfile -t checkpoints < <(completed_snapshots "$year")
    [[ ${#checkpoints[@]} -gt 0 ]] || { echo "No checkpoints for $year." >&2; return 1; }
    if [[ "$selection" == --baseline ]]; then
      echo 'Choose a checkpoint (1 is the earliest retained checkpoint):'
      for index in "${!checkpoints[@]}"; do printf '%s) %s\n' "$((index + 1))" "${checkpoints[$index]##*/}"; done
      echo '0) Cancel'
      choose_number 'Checkpoint: ' "${#checkpoints[@]}" || return 1
      [[ "$CHOICE_INDEX" != 0 ]] || { echo 'Restore cancelled.'; return 0; }
      selection=${checkpoints[$((CHOICE_INDEX - 1))]##*/}
    fi
  fi
  snapshot=$(select_snapshot "$year" "$selection") || return
  if [[ "$explicit_paths" == 0 ]]; then
    collect_changes "$path" "$snapshot" || return
    for relative in "${DELETED_FILES[@]}" "${MODIFIED_FILES[@]}"; do
      [[ -f "$snapshot/$relative" && ! -L "$snapshot/$relative" ]] && candidates+=("$relative")
    done
    [[ ${#candidates[@]} -gt 0 ]] || { echo 'No deleted or modified regular files to restore from this checkpoint.'; return 0; }
    echo 'Choose files to restore:'
    for index in "${!candidates[@]}"; do printf '%s) %q\n' "$((index + 1))" "${candidates[$index]}"; done
    read -r -p 'File numbers separated by spaces, all, or 0 to cancel: ' answer || return 1
    if [[ "$answer" == 0 ]]; then echo 'Restore cancelled.'; return 0
    elif [[ "$answer" == all ]]; then paths=("${candidates[@]}")
    else
      [[ "$answer" =~ ^[0-9\ ]+$ ]] || { echo 'Invalid file selection.' >&2; return 1; }
      read -r -a indices <<< "$answer"
      for index in "${indices[@]}"; do
        [[ "$index" =~ ^[0-9]{1,5}$ ]] && (( 10#$index > 0 && 10#$index <= ${#candidates[@]} )) || {
          echo "Invalid file number: $index" >&2; return 1;
        }
        paths+=("${candidates[$((10#$index - 1))]}")
      done
    fi
  fi
  [[ ${#paths[@]} -gt 0 ]] || { echo 'Select at least one file to restore.' >&2; return 1; }
  for relative in "${paths[@]}"; do
    duplicate=0
    for old in "${unique[@]}"; do [[ "$old" != "$relative" ]] || duplicate=1; done
    [[ "$duplicate" == 0 ]] || continue
    safe_restore_path "$snapshot" "$relative" || return
    safe_restore_path "$path" "$relative" || return
    [[ -f "$snapshot/$relative" ]] || { printf 'Not a regular checkpoint file: %q\n' "$relative" >&2; return 1; }
    if [[ -e "$path/$relative" ]]; then
      [[ -f "$path/$relative" ]] || { printf 'Destination is not a regular file: %q\n' "$relative" >&2; return 1; }
      existing=$((existing + 1))
    fi
    unique+=("$relative")
  done
  echo "Restore preview from ${snapshot##*/}:"
  for relative in "${unique[@]}"; do
    if [[ -e "$path/$relative" ]]; then printf '  Replace: %q\n' "$relative"
    else printf '  Restore: %q\n' "$relative"; fi
  done
  if [[ "$existing" -gt 0 && "$overwrite" == 0 ]]; then
    if [[ "$explicit_paths" == 0 ]] && confirm "Replace $existing existing file(s), keeping their current contents in a new checkpoint?"; then overwrite=1
    else echo 'Existing files are protected. Use --overwrite to explicitly allow replacement.' >&2; return 1; fi
  fi
  if [[ "$yes" == 0 ]]; then
    is_interactive || { echo 'Preview only. Noninteractive restoration requires --yes.' >&2; return 1; }
    confirm "Restore ${#unique[@]} selected file(s)?" || { echo 'Restore cancelled.'; return 0; }
  fi
  assert_paused "$year" || return
  echo 'Saving the current archive before restoring...'
  checkpoint=$(take_snapshot "$year" "$path") || return
  echo "Recovery checkpoint: ${checkpoint##*/}"
  # An interrupted recovery must not leave a year marked finished.
  remember_year "$year" "$path" false || return
  for relative in "${unique[@]}"; do
    safe_restore_path "$snapshot" "$relative" || return
    safe_restore_path "$path" "$relative" || return
    parent=$path/$relative
    parent=${parent%/*}
    mkdir -p -- "$parent" || return
    safe_restore_path "$path" "$relative" || return
    pending=$(mktemp "$parent/.photo-triage-restore.XXXXXX") || return
    cp --reflink=auto --preserve=mode,timestamps -- "$snapshot/$relative" "$pending" || return
    if [[ "$overwrite" == 1 ]]; then mv -fT -- "$pending" "$path/$relative" || return
    else
      # link+unlink publishes without overwriting a file that appeared after the
      # preview. This links only our independent temporary copy, not the backup.
      ln -T -- "$pending" "$path/$relative" || return
      rm -f -- "$pending" || return
    fi
    pending=''
    printf 'Restored: %q\n' "$relative"
  done
  echo 'Restore complete. Start/rescan the year to refresh Immich.'
)
