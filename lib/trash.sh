#!/usr/bin/env bash
# Preserve Immich Trash in the archive, independently of its disposable database.
# HTTP helpers reuse favorites_api's dynamically scoped base_url and token.

ensure_trash_retention() {
  local base_url=$1 token=$2 config payload
  config=$(favorites_api GET admin/config) || return
  jq -e '.trash | (.enabled | type == "boolean") and
    (.days | type == "number" and . >= 0)' <<< "$config" >/dev/null || {
    echo 'Cannot verify Immich Trash retention; refusing to continue.' >&2; return 1;
  }
  if ! jq -e '.trash.enabled and .trash.days >= 36500' <<< "$config" >/dev/null; then
    payload=$(jq -c '.trash.enabled=true | .trash.days=([.trash.days,36500] | max)' <<< "$config") || return
    favorites_api PUT admin/config "$payload" >/dev/null || return
    config=$(favorites_api GET admin/config) || return
    jq -e '.trash.enabled == true and .trash.days >= 36500' <<< "$config" >/dev/null || {
      echo 'Immich did not retain the requested Trash settings.' >&2; return 1;
    }
  fi
}

# Called even when an already healthy stack is reused. Never replace custom
# exclusions. Scan once when adding the exclusion to an existing library.
ensure_year_safety() {
  local year=$1 base_url="http://localhost:$1" token library config payload
  token=$(login_token "$base_url") || return
  ensure_trash_retention "$base_url" "$token" || return
  library=$(find_library "$base_url" "$token" "$year") || return
  config=$(favorites_api GET "libraries/$library") || return
  jq -e --arg path "/import/$year" '.importPaths == [$path] and
    (.exclusionPatterns | type == "array" and all(.[]; type == "string"))' <<< "$config" >/dev/null || return 1
  if ! jq -e '.exclusionPatterns | index("**/.deleted/**") != null' <<< "$config" >/dev/null; then
    payload=$(jq -c '{exclusionPatterns:(.exclusionPatterns + ["**/.deleted/**"] | unique)}' <<< "$config") || return
    favorites_api PUT "libraries/$library" "$payload" >/dev/null || return
    config=$(favorites_api GET "libraries/$library") || return
    jq -e '.exclusionPatterns | index("**/.deleted/**") != null' <<< "$config" >/dev/null || return 1
    trigger_scan "$base_url" "$token" "$library" || return
  fi
}

trash_manifests_dir() { printf '%s/%s/.trash-moves\n' "$SNAPSHOTS_ROOT" "$1"; }

pending_trash_manifest() {
  local dir file pending=''
  dir=$(trash_manifests_dir "$1") || return
  [[ -d "$dir" ]] || return 0
  for file in "$dir"/*.json; do
    [[ -f "$file" ]] || continue
    jq -e '.version == 1 and (.complete | type == "boolean")' "$file" >/dev/null || {
      echo "Invalid Trash move manifest: $file" >&2; return 1;
    }
    if jq -e '.complete == false' "$file" >/dev/null; then
      [[ -z "$pending" ]] || { echo 'Multiple unfinished Trash moves; check the retained manifests.' >&2; return 1; }
      pending=$file
    fi
  done
  printf '%s' "$pending"
}

assert_no_pending_trash() {
  local pending
  pending=$(pending_trash_manifest "$1") || return
  [[ -z "$pending" ]] || {
    echo "Finish the interrupted Trash move before starting $1: ./photo-triage.sh finish $1" >&2; return 1;
  }
}

trash_already_moved() {
  local year=$1 relative=$2 file
  for file in "$(trash_manifests_dir "$year")"/*.json; do
    [[ -f "$file" ]] || continue
    if jq -e --arg source "$relative" 'any(.entries[]; .source == $source and .action == "move" and .done == true)' "$file" >/dev/null; then return 0; fi
  done
  # Managed reconciliation can also move/retire paths (including outside
  # renames). Accept missing Trash originals only with a verified recovery copy.
  local retired="$SNAPSHOTS_ROOT/$year/.sync-retired.json" transaction digest backup
  if [[ -f "$retired" ]]; then
    transaction=$(jq -er --arg path "$relative" '.[$path].transaction | strings | select(test("^[0-9a-f]{32}$"))' "$retired") || return 1
    digest=$(jq -er --arg path "$relative" '.[$path].sha256 | strings | select(test("^[0-9a-f]{64}$"))' "$retired") || return 1
    file="$SNAPSHOTS_ROOT/$year/.sync-files/transactions/$transaction.json"
    backup="$SNAPSHOTS_ROOT/$year/.sync-files/checkpoints/$transaction/$relative"
    [[ -f "$file" && -f "$backup" && ! -L "$backup" ]] || return 1
    jq -e '.complete == true' "$file" >/dev/null || return 1
    [[ $(trash_digest "$backup") == "$digest" ]] && return 0
  fi
  return 1
}

# Only paths exposed by this year's bind mount can become host paths. Data from
# API responses or manifests is never evaluated as shell text.
trash_relative_path() {
  local year=$1 root=$2 container_path=$3
  [[ "$container_path" == "/import/$year/"* ]] || {
    printf 'Trash asset is outside this year: %q\n' "$container_path" >&2; return 1;
  }
  TRASH_RELATIVE=${container_path#"/import/$year/"}
  case "/$TRASH_RELATIVE/" in */.deleted/*) echo 'Refusing to move a file already inside .deleted.' >&2; return 1 ;; esac
  safe_restore_path "$root" "$TRASH_RELATIVE"
}

# Read all pages before selecting, including hidden/stacked and trashed assets.
# Fetch linked Live Photo videos explicitly: some searches omit hidden motion.
collect_trash_plan() (
  local year=$1 root=$2 output=$3 base_url="http://localhost:$1" token library
  local work page=1 response payload next id asset relative candidate action file json short
  work=$(mktemp -d) || return
  trap 'rm -rf -- "$work"' EXIT
  trap 'exit 1' HUP INT TERM
  token=$(login_token "$base_url") || return
  library=$(find_library "$base_url" "$token" "$year") || return
  : > "$work/assets.jsonl"
  while :; do
    payload=$(jq -cn --arg library "$library" --argjson page "$page" \
      '{libraryId:$library,page:$page,size:500,withDeleted:true,withStacked:true}') || return
    response=$(favorites_api POST search/metadata "$payload") || return
    jq -e --arg library "$library" '.assets | (.items | type == "array") and
      all(.items[]; .libraryId == $library and (.id | type == "string" and length > 0) and
        (.originalPath | type == "string" and index("\u0000") == null) and (.isTrashed | type == "boolean") and
        (.livePhotoVideoId == null or (.livePhotoVideoId | type == "string" and length > 0))) and
      (.nextPage == null or (.nextPage | type == "string"))' <<< "$response" >/dev/null || {
      echo 'Invalid or cross-library Trash search response.' >&2; return 1;
    }
    jq -c '.assets.items[]' <<< "$response" >> "$work/assets.jsonl" || return
    next=$(jq -r '.assets.nextPage // empty' <<< "$response") || return
    [[ -n "$next" ]] || break
    if [[ ! "$next" =~ ^[1-9][0-9]*$ ]] || (( 10#$next <= page )); then
      echo 'Invalid Trash search pagination.' >&2; return 1
    fi
    page=$((10#$next))
  done
  jq -sr '.[] | select(.isTrashed and .livePhotoVideoId != null) | .livePhotoVideoId' \
    "$work/assets.jsonl" | LC_ALL=C sort -u > "$work/motion-ids" || return
  while IFS= read -r id; do
    [[ "$id" =~ ^[a-zA-Z0-9-]+$ ]] || { echo 'Invalid motion asset ID.' >&2; return 1; }
    if ! jq -se --arg id "$id" 'any(.[]; .id == $id)' "$work/assets.jsonl" >/dev/null; then
      asset=$(favorites_api GET "assets/$id") || return
      jq -e --arg id "$id" --arg library "$library" '.id == $id and .libraryId == $library and
        (.originalPath | type == "string" and index("\u0000") == null) and (.isTrashed | type == "boolean")' <<< "$asset" >/dev/null || return 1
      printf '%s\n' "$asset" >> "$work/assets.jsonl" || return
    fi
  done < "$work/motion-ids"
  # A motion file still referenced by a kept photo must retain its original copy.
  jq -s '
    unique_by(.id) as $all |
    [$all[] | select(.isTrashed)] as $trashed |
    [$trashed[].livePhotoVideoId | select(. != null)] as $motion |
    [$all[] | select(.isTrashed or (.id as $id | $motion | index($id) != null)) |
      . + {action:(if (.id as $id | any($all[]; .isTrashed == false and .livePhotoVideoId == $id))
        then "copy" else "move" end)}] as $selected |
    {selected:$selected, kept:[$all[] | select(.id as $id | any($selected[]; .id == $id and .action == "move") | not)]}
  ' "$work/assets.jsonl" > "$work/selection.json" || return
  : > "$work/entries.jsonl"
  jq -cj '.selected[] | .originalPath,"\u0000",.action,"\u0000"' "$work/selection.json" > "$work/selected" || return
  while IFS= read -r -d '' file && IFS= read -r -d '' action; do
    # Android motion clips extracted from an embedded photo live in Immich's
    # generated /data tree. The archive original already contains their bytes.
    if [[ "$file" == /data/* ]] && jq -e --arg file "$file" 'any(.selected[];
      .originalPath == $file and .type == "VIDEO" and .visibility == "hidden" and .isTrashed == false)' \
      "$work/selection.json" >/dev/null; then continue; fi
    trash_relative_path "$year" "$root" "$file" || return
    relative=$TRASH_RELATIVE
    if [[ ! -e "$root/$relative" ]]; then
      if trash_already_moved "$year" "$relative"; then continue; fi
      printf 'Trash original is missing; recover it before finishing: %q\n' "$relative" >&2; return 1
    fi
    [[ -f "$root/$relative" ]] || { echo 'Trash originals must be regular files.' >&2; return 1; }
    jq -cn --arg source "$relative" --arg action "$action" \
      '{source:$source,destination:(".deleted/"+$source),action:$action,done:false}' >> "$work/entries.jsonl" || return
    # These are Immich v3.3.5's two sidecar naming conventions.
    short=$relative
    if [[ ${relative##*/} == ?*.* ]]; then short=${relative%.*}; fi
    for candidate in "$relative.xmp" "$short.xmp"; do
      [[ -e "$root/$candidate" || -L "$root/$candidate" ]] || continue
      safe_restore_path "$root" "$candidate" || return
      [[ -f "$root/$candidate" ]] || return 1
      json=$(jq -c --arg source "$candidate" '
        {source:$source,destination:(".deleted/"+$source),done:false,
         action:(if any(.kept[]; ((.originalPath | sub("^/import/[^/]+/"; "")) as $p |
           ($p+".xmp" == $source or ($p | sub("(?<=[^/])\\.[^./]*$"; "") | .+".xmp") == $source)))
           then "copy" else "move" end)}' "$work/selection.json") || return
      printf '%s\n' "$json" >> "$work/entries.jsonl" || return
    done
  done < "$work/selected"
  jq -s --arg root "$root" --arg library "$library" '
    {version:1,photoPath:$root,libraryId:$library,complete:false,
     entries:(group_by(.source) | map(.[0] + {action:(if any(.[]; .action == "copy") then "copy" else "move" end)}))}
  ' "$work/entries.jsonl" > "$output"
)

validate_trash_manifest() {
  local file=$1 root=$2
  jq -e --arg root "$root" '.version == 1 and .photoPath == $root and
    (.complete | type == "boolean") and (.entries | type == "array") and
    all(.entries[]; (.source | type == "string" and length > 0) and
      (.source | index("\u0000") == null) and
      .destination == (".deleted/" + .source) and (.action | IN("move","copy")) and
      (.done | type == "boolean")) and
    ([.entries[].source] | length == (unique | length))' "$file" >/dev/null || {
    echo "Invalid Trash move manifest: $file" >&2; return 1;
  }
}

preview_trash_plan() {
  local file=$1 source destination action
  printf '\nImmich Trash → .deleted/ (%s files, including companions):\n' "$(jq '.entries | length' "$file")"
  while IFS= read -r -d '' source && IFS= read -r -d '' destination && IFS= read -r -d '' action; do
    printf '  %s: %q → %q\n' "$action" "$source" "$destination"
  done < <(jq -cj '.entries[] | .source,"\u0000",.destination,"\u0000",.action,"\u0000"' "$file")
}

trash_digest() {
  local digest
  digest=$(sha256sum < "$1") || return
  printf '%s' "${digest%% *}"
}

# A journal is published only after a checkpoint and validation of the full
# batch. Each entry is rechecked before publishing; an existing destination is
# accepted on retry only when its content matches the recorded source digest.
apply_trash_plan() (
  local year=$1 root=$2 plan=$3 manifest=${4:-} checkpoint state count index entry source destination action digest parent pending=''
  trap 'if [[ -n "$pending" ]]; then rm -f -- "$pending"; fi' EXIT
  trap 'exit 1' HUP INT TERM
  require_tools sha256sum ln cp mktemp || return
  assert_paused "$year" || return
  validate_trash_manifest "$plan" "$root" || return
  count=$(jq '.entries | length' "$plan") || return
  (( count > 0 )) || return 0
  state=$(cat -- "$plan") || return
  if [[ -n "$manifest" ]]; then
    checkpoint=$(jq -er '.checkpoint | strings | select(length > 0)' <<< "$state") || return
    [[ -d "$checkpoint" && ! -L "$checkpoint" ]] || {
      echo 'The interrupted Trash move recovery checkpoint is missing; recover it before retrying.' >&2; return 1;
    }
  fi
  # Fail on every known collision before the first move or checkpoint.
  for ((index=0; index<count; index++)); do
    entry=$(jq -c --argjson i "$index" '.entries[$i]' <<< "$state") || return
    IFS= read -r -d '' source < <(jq -j '.source,"\u0000"' <<< "$entry") || return
    IFS= read -r -d '' destination < <(jq -j '.destination,"\u0000"' <<< "$entry") || return
    case "/$source/" in */.deleted/*) echo 'Invalid Trash source inside .deleted.' >&2; return 1 ;; esac
    safe_restore_path "$root" "$source" || return
    safe_restore_path "$root" "$destination" || return
    if [[ -z "$manifest" ]]; then
      [[ -f "$root/$source" && ! -e "$root/$destination" ]] || {
        printf 'Missing source or destination collision; no Trash files moved: %q\n' "$source" >&2; return 1;
      }
      digest=$(trash_digest "$root/$source") || return
      state=$(jq -c --argjson i "$index" --arg digest "$digest" '.entries[$i].digest=$digest' <<< "$state") || return
    else
      jq -e '.digest | type == "string" and test("^[0-9a-f]{64}$")' <<< "$entry" >/dev/null || return 1
    fi
  done
  if [[ -z "$manifest" ]]; then
    checkpoint=$(take_snapshot "$year" "$root") || return
    state=$(jq -c --arg checkpoint "$checkpoint" '.checkpoint=$checkpoint' <<< "$state") || return
    mkdir -p -- "$(trash_manifests_dir "$year")" || return
    pending=$(mktemp "$(trash_manifests_dir "$year")/finish.XXXXXX") || return
    manifest=$pending.json
    atomic_write "$manifest" "$state" || return
    rm -f -- "$pending" || return
    pending=''
  fi
  remember_year "$year" "$root" false || return
  for ((index=0; index<count; index++)); do
    entry=$(jq -c --argjson i "$index" '.entries[$i]' <<< "$state") || return
    if jq -e '.done' <<< "$entry" >/dev/null; then continue; fi
    IFS= read -r -d '' source < <(jq -j '.source,"\u0000"' <<< "$entry") || return
    IFS= read -r -d '' destination < <(jq -j '.destination,"\u0000"' <<< "$entry") || return
    action=$(jq -r '.action' <<< "$entry") || return
    digest=$(jq -r '.digest' <<< "$entry") || return
    safe_restore_path "$root" "$source" || return
    safe_restore_path "$root" "$destination" || return
    if [[ -e "$root/$destination" ]]; then
      [[ -f "$root/$destination" && $(trash_digest "$root/$destination") == "$digest" ]] || {
        printf 'Trash destination differs from the recorded file: %q\n' "$destination" >&2; return 1;
      }
    else
      [[ -f "$root/$source" && $(trash_digest "$root/$source") == "$digest" ]] || {
        printf 'Trash source changed or disappeared: %q\n' "$source" >&2; return 1;
      }
      parent=$root/${destination%/*}
      mkdir -p -- "$parent" || return
      safe_restore_path "$root" "$destination" || return
      # Publish an independent copy without replacing anything. Keeping source
      # until publication makes cross-filesystem moves and interruptions safe.
      pending=$(mktemp "$parent/.photo-triage-trash.XXXXXX") || return
      cp --reflink=auto --preserve=mode,timestamps -- "$root/$source" "$pending" || return
      [[ $(trash_digest "$pending") == "$digest" ]] || return 1
      ln -T -- "$pending" "$root/$destination" || return
      rm -f -- "$pending" || return
      pending=''
    fi
    if [[ "$action" == move && -e "$root/$source" ]]; then
      [[ -f "$root/$source" && $(trash_digest "$root/$source") == "$digest" ]] || return 1
      rm -- "$root/$source" || return
    fi
    state=$(jq -c --argjson i "$index" '.entries[$i].done=true' <<< "$state") || return
    atomic_write "$manifest" "$state" || return
    printf 'Preserved in .deleted/ (%s): %q\n' "$action" "$source"
  done
  state=$(jq -c '.complete=true' <<< "$state") || return
  atomic_write "$manifest" "$state" || return
  echo "Trash preservation complete: $count files. Nothing in .deleted/ is purged automatically."
)
