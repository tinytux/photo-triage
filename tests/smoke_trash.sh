#!/usr/bin/env bash
# Opt-in live test. Creates only synthetic photos and an isolated Compose project.
set -euo pipefail

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=photo-triage.sh
source "$PROJECT_DIR/photo-triage.sh"
require_tools python3 docker jq curl rsync flock sha256sum || exit 1
require_docker || exit 1
# Shell variables override Compose dotenv values. Do not inherit any host path
# overrides: every bind mount in this test must stay inside its temporary root.
unset COMPOSE_PROJECT_NAME YEAR WEB_PORT DB_USERNAME DB_PASSWORD DB_DATABASE_NAME
unset PHOTO_PATH UPLOAD_LOCATION DB_DATA_LOCATION PUID PGID
export IMMICH_VERSION=$IMMICH_VERSION_DEFAULT

SMOKE_ROOT=$(mktemp -d /tmp/photo-triage-smoke.XXXXXX)
SMOKE_PROJECT="photo-triage-smoke-${SMOKE_ROOT##*.}"
SMOKE_PROJECT=${SMOKE_PROJECT,,}
SMOKE_YEAR=9876
TOOL_DIR=$SMOKE_ROOT/tool
STACKS_DIR=$TOOL_DIR/stacks
SNAPSHOTS_ROOT=$TOOL_DIR/snapshots
COMPOSE_FILE=$TOOL_DIR/docker-compose.yml
MODEL_CACHE_VOLUME=$SMOKE_PROJECT-models
HEALTH_TIMEOUT=300
export FAVORITE_SYNC_TIMEOUT=300
mkdir -p "$TOOL_DIR" "$SMOKE_ROOT/archive/$SMOKE_YEAR/.deleted"

compose() {
  local year=$1; shift
  docker compose -p "$SMOKE_PROJECT" -f "$COMPOSE_FILE" --env-file "$(stack_env_file "$year")" "$@"
}

cleanup() {
  local status=$?
  trap - EXIT
  if [[ -f "$(stack_env_file "$SMOKE_YEAR")" ]]; then
    if (( status != 0 )); then compose "$SMOKE_YEAR" logs --no-color --tail 60 immich-server >&2 || true; fi
    if compose "$SMOKE_YEAR" down -v && reclaim_database_directory "$SMOKE_YEAR"; then
      rm -rf -- "$SMOKE_ROOT"
    else echo "Cleanup incomplete; disposable data remains in $SMOKE_ROOT" >&2; fi
  else rm -rf -- "$SMOKE_ROOT"; fi
  docker volume rm "$MODEL_CACHE_VOLUME" >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# Remove fixed container names and use a private model volume. Disable model
# downloads and reverse geocoding only in this disposable test configuration.
python3 - "$PROJECT_DIR/docker-compose.yml" "$COMPOSE_FILE" "$MODEL_CACHE_VOLUME" "$SMOKE_ROOT/archive/$SMOKE_YEAR" <<'PY'
from pathlib import Path
import binascii
import struct
import sys
import zlib

source, destination, cache, archive = sys.argv[1:]
text = '\n'.join(line for line in Path(source).read_text().splitlines()
                 if 'container_name:' not in line)
Path(destination).write_text(text.replace('immich-ml-model-cache', cache) + '\n')

def chunk(kind, data):
    return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', binascii.crc32(kind + data) & 0xffffffff)

for name, color in [('keep.png', (0, 128, 0)), ('reject.png', (200, 0, 0)),
                    ('.deleted/preexisting.png', (0, 0, 200))]:
    rows = b''.join(b'\0' + bytes(color) * 64 for _ in range(64))
    image = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 64, 64, 8, 2, 0, 0, 0))
    image += chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')
    (Path(archive) / name).write_bytes(image)
(Path(archive) / 'reject.png.xmp').write_text('''<?xml version="1.0"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="3"/>
</rdf:RDF></x:xmpmeta>''')
PY

# Configure the real server before requesting its first library scan.
configure_immich() {
  local base_url=$1 year=$2 token owner library config
  token=$(get_access_token "$base_url") || return
  config=$(favorites_api GET admin/config) || return
  config=$(jq -c '.machineLearning.enabled=false | .reverseGeocoding.enabled=false' <<< "$config") || return
  favorites_api PUT admin/config "$config" >/dev/null || return
  owner=$(get_admin_user_id "$base_url" "$token") || return
  enable_user_preferences "$base_url" "$token" || return
  ensure_trash_retention "$base_url" "$token" || return
  library=$(ensure_library "$base_url" "$token" "$owner" "/import/$year" "Smoke test") || return
  trigger_scan "$base_url" "$token" "$library"
}

with_year_lock "$SMOKE_YEAR" cmd_start "$SMOKE_YEAR" --root "$SMOKE_ROOT/archive"
base_url=http://localhost:$SMOKE_YEAR
token=$(login_token "$base_url")
library=$(find_library "$base_url" "$token" "$SMOKE_YEAR")
assets=$(favorites_api POST search/metadata "$(jq -cn --arg library "$library" '{libraryId:$library,withDeleted:true,withStacked:true}')")
jq -e '.assets.items | length == 2 and all(.[]; .originalPath | contains("/.deleted/") | not)' <<< "$assets" >/dev/null
asset=$(jq -er '.assets.items[] | select(.originalFileName == "reject.png") | .id' <<< "$assets")
# This is the same soft-delete endpoint used by Immich's normal Delete action.
favorites_api DELETE assets "$(jq -cn --arg id "$asset" '{ids:[$id],force:false}')" >/dev/null
favorites_api GET "assets/$asset" | jq -e '.isTrashed == true' >/dev/null
with_year_lock "$SMOKE_YEAR" cmd_stop "$SMOKE_YEAR"
[[ -f "$SMOKE_ROOT/archive/$SMOKE_YEAR/reject.png" ]]
with_year_lock "$SMOKE_YEAR" cmd_finish "$SMOKE_YEAR" --yes
[[ ! -e "$SMOKE_ROOT/archive/$SMOKE_YEAR/reject.png" ]]
[[ -f "$SMOKE_ROOT/archive/$SMOKE_YEAR/.deleted/reject.png" ]]
[[ -f "$SMOKE_ROOT/archive/$SMOKE_YEAR/.deleted/reject.png.xmp" ]]
[[ -f "$SMOKE_ROOT/archive/$SMOKE_YEAR/keep.png" ]]
with_year_lock "$SMOKE_YEAR" cmd_start "$SMOKE_YEAR"
token=$(login_token "$base_url")
with_year_lock "$SMOKE_YEAR" cmd_rescan "$SMOKE_YEAR"
favorites_wait library metadataExtraction sidecar
assets=$(favorites_api POST search/metadata "$(jq -cn --arg library "$library" '{libraryId:$library,withDeleted:true,withStacked:true}')")
jq -e '.assets.items | all(.[]; .originalPath | contains("/.deleted/") | not)' <<< "$assets" >/dev/null
favorites_api GET "libraries/$library/statistics" | jq -e '.photos == 1' >/dev/null
echo 'PASS: Delete → Trash → Finish → .deleted/, sidecars preserved, excluded after restart/rescan.'
