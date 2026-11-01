#!/usr/bin/env bash
# Immich v3.3.5: persist hearts as the exact, top-level Favorite tag.

favorites_api() {
  local method=$1 endpoint=$2 body=${3:-}
  local -a args=(--connect-timeout 3 --max-time 30 -fsS -X "$method"
    "$base_url/api/$endpoint" -H "Authorization: Bearer $token")
  if [[ -n "$body" ]]; then args+=(-H 'Content-Type: application/json' --data-binary "$body"); fi
  curl "${args[@]}"
}

# Wait only for jobs which can affect imported tags or sidecar durability.
# Two idle passes avoid treating a transition between dependent queues as done.
favorites_wait() {
  local queue status counts busy failed idle=0 started=$SECONDS reported=-30
  local timeout=${FAVORITE_SYNC_TIMEOUT:-1800}
  [[ "$timeout" =~ ^[1-9][0-9]*$ ]] || { echo 'FAVORITE_SYNC_TIMEOUT must be a positive number of seconds.' >&2; return 1; }
  while (( SECONDS - started < timeout )); do
    busy=0
    for queue in "$@"; do
      status=$(favorites_api GET "queues/$queue") || return
      counts=$(jq -er --arg queue "$queue" '
        select(.name == $queue and (.isPaused | type == "boolean")) | .statistics |
        select(all([.active,.waiting,.delayed,.paused,.failed][]; type == "number" and . >= 0)) |
        "\(.active + .waiting + .delayed + .paused) \(.failed)"
      ' <<< "$status") || { echo "Cannot verify the $queue queue; favorites synchronization stopped." >&2; return 1; }
      read -r status failed <<< "$counts"
      if (( failed > 0 )); then
        echo "The $queue queue has failed jobs. Retry them in Immich, then retry favorites synchronization." >&2
        return 1
      fi
      busy=$((busy + status))
    done
    if (( busy == 0 )); then idle=$((idle + 1)); else idle=0; fi
    (( idle < 2 )) || return 0
    if (( SECONDS - started - reported >= 30 )); then
      echo "Waiting for import/metadata/XMP jobs before synchronizing favorites ($busy pending)..."
      reported=$((SECONDS - started))
    fi
    sleep 2
  done
  echo 'Favorites synchronization timed out. Let Immich finish processing, then retry; stack data is retained.' >&2
  return 1
}

# Collect all pages before changing anything: mutations must not shift pagination.
# The optional tag filter avoids relying on search responses containing tag data.
favorites_search() {
  local tag=${1:-} page=1 response payload next
  while :; do
    payload=$(jq -cn --arg library "$library" --arg tag "$tag" --argjson page "$page" '
      {libraryId:$library,page:$page,size:500,withDeleted:true,withStacked:true} +
      (if $tag == "" then {} else {tagIds:[$tag]} end)') || return
    response=$(favorites_api POST search/metadata "$payload") || return
    jq -e '
      .assets | (.items | type == "array") and
      all(.items[]; (.id | type == "string") and (.isFavorite | type == "boolean") and
        (.isOffline | type == "boolean")) and
      (.nextPage == null or (.nextPage | type == "string"))
    ' <<< "$response" >/dev/null || { echo 'Invalid asset search response during favorites synchronization.' >&2; return 1; }
    jq -c '.assets.items[] | select(.isOffline == false) | {id,isFavorite}' <<< "$response" || return
    next=$(jq -r '.assets.nextPage // empty' <<< "$response") || return
    [[ -n "$next" ]] || return 0
    [[ "$next" =~ ^[1-9][0-9]*$ ]] && (( 10#$next > page )) || { echo 'Invalid asset search pagination.' >&2; return 1; }
    page=$((10#$next))
  done
}

# Keep HTTP bodies bounded, and check per-asset failures even after HTTP success.
favorites_update() {
  local method=$1 endpoint=$2 file=$3 heart=${4:-} offset=0 payload result count
  count=$(jq 'length' "$file") || return
  while (( offset < count )); do
    payload=$(jq -c --argjson offset "$offset" --arg heart "$heart" '
      {ids: .[$offset:$offset+500]} +
      (if $heart == "" then {} else {isFavorite:($heart == "true")} end)' "$file") || return
    result=$(favorites_api "$method" "$endpoint" "$payload") || return
    if [[ "$endpoint" != assets ]]; then
      jq -e --argjson request "$payload" '
        type == "array" and (map(.id) | sort) == ($request.ids | sort) and all(.[]; .success == true)
      ' <<< "$result" >/dev/null || { echo 'Immich could not update every Favorite tag; retry synchronization.' >&2; return 1; }
    fi
    offset=$((offset + 500))
  done
}

sync_favorites() (
  local year=$1 mode=${2:-export} base_url="http://localhost:$1" token library tags tag state work
  local state_file="$STACKS_DIR/$1/.favorite-assets.json"
  [[ "$mode" == restore || "$mode" == export ]] || return 1
  work=$(mktemp -d) || return
  trap 'rm -rf -- "$work"' EXIT
  trap 'exit 1' HUP INT TERM
  token=$(login_token "$base_url") || return
  library=$(find_library "$base_url" "$token" "$year") || return
  echo "Synchronizing favorites for $year..."
  favorites_wait library metadataExtraction sidecar || return
  tags=$(favorites_api GET tags) || return
  tag=$(jq -er 'select(type == "array") | [ .[] | select(.value == "Favorite") ] |
    if length == 0 then "" elif length == 1 then .[0].id | strings else error("Duplicate Favorite tags") end' <<< "$tags") || return
  favorites_search > "$work/assets.jsonl" || return
  if [[ -n "$tag" ]]; then favorites_search "$tag" > "$work/tagged.jsonl" || return
  else : > "$work/tagged.jsonl"; fi
  if [[ -f "$state_file" ]]; then
    state=$(jq -ce 'select(type == "object" and (.libraryId | type == "string") and
      (.assets | type == "object") and all(.assets[]; . == true))' "$state_file") || {
      echo "Cannot read favorites initialization state: $state_file" >&2; return 1;
    }
  else state='{"libraryId":"","assets":{}}'; fi
  printf '%s\n' "$state" > "$work/state.json" || return

  # Only new asset IDs inherit the tag. Replaying old tags on every resume would
  # undo a user's unfavorite action before its tag has been exported.
  jq -sn --arg library "$library" --slurpfile state "$work/state.json" \
    --slurpfile assets "$work/assets.jsonl" --slurpfile tagged "$work/tagged.jsonl" '
    ($tagged | map({key:.id,value:true}) | from_entries) as $tagged |
    (if $state[0].libraryId == $library then $state[0].assets else {} end) as $known |
    [$assets[] | select(.isFavorite == false and $tagged[.id] == true and $known[.id] != true) | .id]
  ' > "$work/restore.json" || return
  favorites_update PUT assets "$work/restore.json" true || return

  if [[ "$mode" == export ]]; then
    jq -sn --slurpfile assets "$work/assets.jsonl" --slurpfile tagged "$work/tagged.jsonl" \
      --slurpfile restored "$work/restore.json" '
      ($tagged | map({key:.id,value:true}) | from_entries) as $tagged |
      ($restored[0] | map({key:.,value:true}) | from_entries) as $restored |
      {add:[$assets[] | select((.isFavorite or $restored[.id] == true) and $tagged[.id] != true) | .id],
       remove:[$assets[] | select(.isFavorite == false and $restored[.id] != true and $tagged[.id] == true) | .id]}
    ' > "$work/changes.json" || return
    jq '.add' "$work/changes.json" > "$work/add.json" || return
    jq '.remove' "$work/changes.json" > "$work/remove.json" || return
    if [[ -z "$tag" ]] && jq -e 'length > 0' "$work/add.json" >/dev/null; then
      tags=$(favorites_api PUT tags '{"tags":["Favorite"]}') || return
      tag=$(jq -er '[.[] | select(.value == "Favorite")][0].id | strings | select(length > 0)' <<< "$tags") || return
    fi
    if [[ -n "$tag" ]]; then
      favorites_update PUT "tags/$tag/assets" "$work/add.json" || return
      favorites_update DELETE "tags/$tag/assets" "$work/remove.json" || return
    fi
    favorites_wait library metadataExtraction sidecar || return
  fi
  # Publish only after successful updates/writes. This stack-local state is
  # discarded with its database; XMP tags are the durable copy across cleanup.
  state=$(jq -sn --arg library "$library" --slurpfile state "$work/state.json" \
    --slurpfile assets "$work/assets.jsonl" '
    {libraryId:$library,assets:((if $state[0].libraryId == $library then $state[0].assets else {} end) +
      ($assets | map({key:.id,value:true}) | from_entries))}') || return
  atomic_write "$state_file" "$state" || return
  echo "Favorites synchronized for $year."
)

cmd_sync_favorites() {
  [[ $(stack_activity "$1") == active ]] || { echo "Start $1 before synchronizing favorites." >&2; return 1; }
  sync_favorites "$1" export
}

# Finishing a paused year briefly starts its existing stack to save DB-only
# hearts and optionally collect a Trash move plan. Always pause again, including
# on API/job failures; never clean up then.
finish_favorites() {
  local year=$1 plan=${2:-} activity result=0 path
  activity=$(stack_activity "$year") || return
  case "$activity" in
    inactive)
      echo "Starting the paused $year stack to save favorites..."
      compose "$year" up -d || result=$?
      if [[ "$result" == 0 ]]; then
        wait_for_server "http://localhost:$year" "$HEALTH_TIMEOUT" || result=$?
      fi ;;
    active) ;;
    *) echo "Cannot inspect $year before saving favorites. Check Docker." >&2; return 1 ;;
  esac
  if [[ "$result" == 0 ]]; then ensure_year_safety "$year" || result=$?; fi
  if [[ "$result" == 0 ]]; then sync_favorites "$year" export || result=$?; fi
  if [[ "$result" == 0 && -n "$plan" ]]; then
    if path=$(resolve_photo_path "$year"); then
      collect_trash_plan "$year" "$path" "$plan" || result=$?
    else result=$?; fi
  fi
  compose "$year" stop || return
  return "$result"
}
