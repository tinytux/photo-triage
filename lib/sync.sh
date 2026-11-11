#!/usr/bin/env bash
# Worker entrypoints. The Python worker holds .workflow.lock across these calls.

refresh_sync_metadata() {
  local year=$1 file="$SNAPSHOTS_ROOT/$1/.sync-refresh.json"
  [[ -f "$file" ]] || return 0
  jq -e 'type == "object"' "$file" >/dev/null || return
  [[ $(jq 'length' "$file") -gt 0 ]] || return 0
  require_tools python3 || return
  PHOTO_SYNC_API_EMAIL="$ADMIN_EMAIL" PHOTO_SYNC_API_PASSWORD="$ADMIN_PASSWORD" \
    PHOTO_SYNC_FAVORITES_STATE="$STACKS_DIR/$year/.favorite-assets.json" \
    python3 -B "$TOOL_DIR/lib/sync_metadata.py" "$year" "$file"
}

sync_prepare_year() (
  local year=$1 root=$2 path work plan pending
  path=$(realpath -m -- "$root/$year") || return
  if [[ -f "$(workflow_file "$year")" && ! -d "$path" ]]; then
    echo "The saved working year is unavailable: $path. Restore its folder or mount before syncing." >&2
    return 1
  fi
  mkdir -p -- "$path" || return
  remember_year "$year" "$path" false || return
  work=$(mktemp -d) || return
  trap 'rm -rf -- "$work"' EXIT
  plan=$work/trash.json
  pending=$(pending_trash_manifest "$year") || return
  if [[ -n "$pending" ]]; then
    assert_paused "$year" || return
    cp -- "$pending" "$plan" || return
  elif [[ -f "$(stack_env_file "$year")" ]]; then
    # Apply reconciled XMP before exporting a retained database's old hearts.
    if [[ -f "$SNAPSHOTS_ROOT/$year/.sync-refresh.json" ]] &&
       jq -e 'length > 0' "$SNAPSHOTS_ROOT/$year/.sync-refresh.json" >/dev/null; then
      cmd_start "$year" --root "$root" || return
    fi
    finish_favorites "$year" "$plan" || return
  else
    jq -cn --arg root "$path" '{version:1,photoPath:$root,complete:false,entries:[]}' > "$plan" || return
  fi
  assert_paused "$year" || return
  apply_trash_plan "$year" "$path" "$plan" "$pending" || return
  echo 'Working metadata and Trash are preserved; publication is still pending.'
)

sync_commit_year() {
  local year=$1 cleanup=$2 path
  assert_paused "$year" || return
  path=$(resolve_photo_path "$year") || return
  if [[ "$cleanup" == --cleanup && -f "$(stack_env_file "$year")" ]]; then
    cmd_destroy "$year" --yes || return
  fi
  remember_year "$year" "$path" true || return
  echo "$year is finished and published."
}
