#!/usr/bin/env bash
# Curl/jq helpers for configuring Immich (admin user + external library) over its REST API.
set -euo pipefail

ADMIN_EMAIL=${PHOTO_TRIAGE_ADMIN_EMAIL:-admin@local}
ADMIN_PASSWORD=${PHOTO_TRIAGE_ADMIN_PASSWORD:-admin}
ADMIN_NAME=${PHOTO_TRIAGE_ADMIN_NAME:-Admin}

# wait_for_server <base_url> <timeout_seconds>
wait_for_server() {
  local base_url=$1 timeout=$2 waited=0
  until curl --connect-timeout 2 --max-time 5 -fsS -o /dev/null "${base_url}/api/server/ping" 2>/dev/null; do
    if (( waited >= timeout )); then
      echo "Timed out waiting for Immich server at ${base_url}" >&2
      return 1
    fi
    sleep 2
    waited=$((waited + 2))
  done
}

# A login without an attempted signup, used when inspecting an existing session.
login_token() {
  local payload
  payload=$(jq -cn --arg email "$ADMIN_EMAIL" --arg password "$ADMIN_PASSWORD" '{email:$email,password:$password}') || return
  curl --connect-timeout 3 --max-time 15 -fsS -X POST "$1/api/auth/login" \
    -H 'Content-Type: application/json' \
    -d "$payload" \
    | jq -er '.accessToken | strings | select(length > 0)'
}

find_library() {
  local base_url=$1 token=$2 year=$3
  curl --connect-timeout 3 --max-time 15 -fsS "${base_url}/api/libraries" \
    -H "Authorization: Bearer $token" | jq -er --arg path "/import/$year" '
      [.[] | select(.importPaths == [$path])][0].id | strings | select(length > 0)'
}

verified_library() {
  local base_url=$1 year=$2 token library
  token=$(login_token "$base_url") || return
  library=$(find_library "$base_url" "$token" "$year") || return
  curl --connect-timeout 3 --max-time 15 -fsS "$base_url/api/users/me/preferences" \
    -H "Authorization: Bearer $token" | jq -e '.ratings.enabled == true and .tags.enabled == true' >/dev/null || return
  printf '%s\n' "$library"
}

# These read-only endpoints match Immich v3.3.5's OpenAPI specification. A
# zero-length queue is not evidence that all thumbnail/metadata work is finished.
show_import_status() {
  local base_url=$1 year=$2 token library queue counts stats
  if ! token=$(login_token "$base_url" 2>/dev/null) || ! library=$(find_library "$base_url" "$token" "$year" 2>/dev/null); then
    echo 'Import status unavailable. Open Immich to check progress.'
    return 0
  fi
  if queue=$(curl --connect-timeout 3 --max-time 10 -fsS "$base_url/api/queues/library" -H "Authorization: Bearer $token" 2>/dev/null) &&
     counts=$(jq -er '
       select(.name == "library" and (.isPaused | type == "boolean")) |
       . as $queue | .statistics |
       select(all([.active,.waiting,.delayed,.paused,.failed][]; type == "number" and . >= 0)) |
       "Import scan: \(.active) running, \(.waiting + .delayed + .paused) queued, \(.failed) failed\(if $queue.isPaused then " (queue paused)" else "" end). Background processing may continue."
     ' <<< "$queue" 2>/dev/null); then
    echo "$counts"
  else echo 'Import status unavailable. Open Immich to check progress.'; fi
  if stats=$(curl --connect-timeout 3 --max-time 10 -fsS "$base_url/api/libraries/$library/statistics" -H "Authorization: Bearer $token" 2>/dev/null) &&
     counts=$(jq -er 'select(all([.photos,.videos][]; type == "number" and . >= 0)) | "Photos available: \(.photos); videos available: \(.videos)."' <<< "$stats" 2>/dev/null); then
    echo "$counts"
  else echo 'Available asset counts unavailable.'; fi
  return 0
}

# get_access_token <base_url>
# Signs up the configured admin on first run, then logs in. Prints the access token.
get_access_token() {
  local base_url=$1 payload
  payload=$(jq -cn --arg email "$ADMIN_EMAIL" --arg password "$ADMIN_PASSWORD" --arg name "$ADMIN_NAME" '{email:$email,password:$password,name:$name}') || return
  curl --connect-timeout 3 --max-time 15 -fsS -X POST "${base_url}/api/auth/admin-sign-up" \
    -H 'Content-Type: application/json' \
    -d "$payload" \
    >/dev/null 2>&1 || true # ignore failure: admin already exists after the first run

  login_token "$base_url"
}

# get_admin_user_id <base_url> <token>
get_admin_user_id() {
  local base_url=$1 token=$2
  curl --connect-timeout 3 --max-time 15 -fsS "${base_url}/api/users/me" -H "Authorization: Bearer ${token}" \
    | jq -er '.id | strings | select(length > 0)'
}

# ensure_library <base_url> <token> <owner_id> <import_path> <library_name>
# Creates the external library if none already has this import path, then (re)applies
# import paths and exclusion patterns. Prints the library id.
ensure_library() {
  local base_url=$1 token=$2 owner_id=$3 import_path=$4 name=$5
  local auth_header="Authorization: Bearer ${token}"
  local library_id libraries exclusions payload

  libraries=$(curl --connect-timeout 3 --max-time 15 -fsS "${base_url}/api/libraries" -H "$auth_header") || return
  library_id=$(jq -r --arg p "$import_path" '
        if type != "array" then error("Expected a library array") else
          [.[] | select(any(.importPaths[]?; . == $p))][0]
          | if . == null then "" else
              .id | if type == "string" and length > 0 then . else error("Missing library id") end
            end
        end' <<< "$libraries") || return
  exclusions=$(jq -ce --arg id "$library_id" '
    ([.[] | select(.id == $id)][0].exclusionPatterns // []) |
    select(type == "array" and all(.[]; type == "string"))
  ' <<< "$libraries") || return

  if [[ -z "$library_id" ]]; then
    library_id=$(curl --connect-timeout 3 --max-time 15 -fsS -X POST "${base_url}/api/libraries" -H "$auth_header" \
      -H 'Content-Type: application/json' \
      -d "{\"ownerId\":\"${owner_id}\",\"name\":\"${name}\"}" \
      | jq -er '.id | strings | select(length > 0)') || return
  fi

  payload=$(jq -cn --arg path "$import_path" --argjson exclusions "$exclusions" '
    {importPaths:[$path],exclusionPatterns:($exclusions +
      ["**/.deleted/**","**/*.xmp_original","**/*_original.xmp","**/*_original"] | unique)}') || return
  curl --connect-timeout 3 --max-time 15 -fsS -X PUT "${base_url}/api/libraries/${library_id}" -H "$auth_header" \
    -H 'Content-Type: application/json' \
    -d "$payload" \
    >/dev/null || return

  echo "$library_id"
}

# trigger_scan <base_url> <token> <library_id>
trigger_scan() {
  local base_url=$1 token=$2 library_id=$3
  curl --connect-timeout 3 --max-time 15 -fsS -X POST "${base_url}/api/libraries/${library_id}/scan" \
    -H "Authorization: Bearer ${token}" -H 'Content-Type: application/json' -d '{}' >/dev/null
}

# enable_user_preferences <base_url> <token>
# Turns on the Ratings and Tags features, which are off by default and otherwise hide
# the star-rating widget and tag editor from the web UI.
enable_user_preferences() {
  local base_url=$1 token=$2
  curl --connect-timeout 3 --max-time 15 -fsS -X PUT "${base_url}/api/users/me/preferences" \
    -H "Authorization: Bearer ${token}" -H 'Content-Type: application/json' \
    -d '{"ratings":{"enabled":true},"tags":{"enabled":true,"sidebarWeb":true}}' >/dev/null
}

# configure_immich <base_url> <year>
# Full idempotent setup: admin user, external library for the year, trigger scan.
configure_immich() {
  local base_url=$1 year=$2
  local token owner_id library_id import_path="/import/${year}"

  token=$(get_access_token "$base_url") || return
  owner_id=$(get_admin_user_id "$base_url" "$token") || return
  enable_user_preferences "$base_url" "$token" || return
  ensure_trash_retention "$base_url" "$token" || return
  library_id=$(ensure_library "$base_url" "$token" "$owner_id" "$import_path" "Year ${year}") || return
  trigger_scan "$base_url" "$token" "$library_id"
}
