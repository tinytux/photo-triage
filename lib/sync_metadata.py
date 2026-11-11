#!/usr/bin/env python3
"""Refresh only reconciled assets using the pinned Immich v3.3.5 API.

API contract: immich-app/immich v3.3.5 open-api/immich-openapi-specs.json.
Desired XMP values are captured before Immich can rewrite the sidecars.
"""
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from source_sync import (SyncError, atomic_json, bundles, companion_paths, read_json,
                         rejected, same_entry, safe_path)

DC = "{http://purl.org/dc/elements/1.1/}"
LR = "{http://ns.adobe.com/lightroom/1.0/}"
XMP = "{http://ns.adobe.com/xap/1.0/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"


def xmp_values(path):
    try:
        tree = ET.parse(path)
    except (ET.ParseError, OSError) as exc:
        raise SyncError(f"Cannot read XMP: {path}: {exc}") from exc
    root = tree.getroot()
    hierarchical = root.find(".//" + LR + "hierarchicalSubject")
    subjects = hierarchical if hierarchical is not None else root.find(".//" + DC + "subject")
    tags = sorted(set(e.text for e in subjects.iter(RDF + "li") if e.text)) if subjects is not None else []
    # Immich's full tag paths use '/', Lightroom encodes the same hierarchy '|'.
    if hierarchical is not None:
        tags = [t.replace("|", "/") for t in tags]
    rating = root.findtext(".//" + XMP + "Rating")
    if rating is None:
        rating = next((e.attrib[XMP + "Rating"] for e in root.iter() if XMP + "Rating" in e.attrib), None)
    try:
        rating = int(rating) if rating is not None else None
    except ValueError as exc:
        raise SyncError(f"Invalid XMP rating in {path}") from exc
    if rating == 0:
        rating = None
    if rating not in (None, -1, 1, 2, 3, 4, 5):
        raise SyncError(f"Invalid XMP rating in {path}")
    return {"tags": tags, "rating": rating, "favorite": "Favorite" in tags}


def refresh_plan(root, before, after, existing=None):
    result = dict(existing or {})
    retired = set(result.pop("__trash__", []))
    old_bundles = bundles(before)
    new_bundles = bundles(after)
    retired.update(path for path, bundle in old_bundles.items()
                   if bundle["media"] and not rejected(bundle) and path not in new_bundles)
    retired.difference_update(path for path, bundle in new_bundles.items() if bundle["media"] and not rejected(bundle))
    for path in list(result):
        if path not in new_bundles or rejected(new_bundles[path]):
            del result[path]
    for path, bundle in new_bundles.items():
        if not bundle["media"] or rejected(bundle):
            continue
        old = old_bundles.get(path)
        if old == bundle:
            continue
        values = []
        for role, companion in companion_paths(path).items():
            if role in bundle["files"]:
                values.append(xmp_values(safe_path(root, companion)))
        if len(values) == 2 and values[0] != values[1]:
            raise SyncError(f"Conflicting XMP conventions for {path!r}; preserved both files")
        if values:
            result[path] = values[0]
        elif old and any(role in old["files"] for role in ("append", "stem")):
            result[path] = {"tags": [], "rating": None, "favorite": False}
        else:
            result[path] = {}
    if retired:
        result["__trash__"] = sorted(retired)
    return result


class Immich:
    def __init__(self, year):
        self.base = f"http://localhost:{year}/api/"
        self.token = None
        response = self.call("POST", "auth/login", {
            "email": os.environ["PHOTO_SYNC_API_EMAIL"],
            "password": os.environ["PHOTO_SYNC_API_PASSWORD"]})
        self.token = response["accessToken"]

    def call(self, method, endpoint, data=None):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + endpoint,
                                     json.dumps(data).encode() if data is not None else None,
                                     headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as exc:
            # Never include request headers, credentials, or response bodies.
            raise SyncError(f"Immich {method} {endpoint}: HTTP {exc.code}") from None

    def wait(self):
        until = time.monotonic() + int(os.environ.get("FAVORITE_SYNC_TIMEOUT", "1800"))
        idle = 0
        while time.monotonic() < until:
            busy = 0
            for queue in ("library", "metadataExtraction", "sidecar"):
                stats = self.call("GET", "queues/" + queue)["statistics"]
                if stats["failed"]:
                    raise SyncError(f"Immich {queue} has failed jobs; retry them before continuing")
                busy += sum(stats[k] for k in ("active", "waiting", "delayed", "paused"))
            idle = idle + 1 if busy == 0 else 0
            if idle >= 2:
                return
            time.sleep(2)
        raise SyncError("Metadata refresh timed out; pending refresh retained")

    def assets(self, year):
        libraries = self.call("GET", "libraries")
        library = next(l["id"] for l in libraries if l["importPaths"] == [f"/import/{year}"])
        page, result = 1, {}
        while True:
            data = self.call("POST", "search/metadata", {
                "libraryId": library, "page": page, "size": 500, "withDeleted": True, "withStacked": True})["assets"]
            for asset in data["items"]:
                if asset.get("libraryId") == library:
                    result[asset["originalPath"]] = asset
            if data["nextPage"] is None:
                break
            next_page = int(data["nextPage"])
            if next_page <= page:
                raise SyncError("Invalid Immich pagination")
            page = next_page
        # Search may omit hidden Live Photo videos even with withStacked. Fetch
        # their IDs explicitly, as Trash preservation does, and stay in-library.
        seen = {a["id"] for a in result.values()}
        linked = {a["livePhotoVideoId"] for a in result.values() if a.get("livePhotoVideoId")} - seen
        for identity in linked:
            asset = self.call("GET", "assets/" + identity)
            if asset.get("libraryId") == library and asset["originalPath"].startswith(f"/import/{year}/"):
                result[asset["originalPath"]] = asset
        return result


def refresh(year, file, api=None, initialized=None):
    plan = read_json(file, {})
    if not plan:
        return
    api = api or Immich(year)
    if initialized is None and os.environ.get("PHOTO_SYNC_FAVORITES_STATE"):
        initialized = set(read_json(os.environ["PHOTO_SYNC_FAVORITES_STATE"], {}).get("assets", {}))
    api.wait()
    assets = api.assets(year)
    seen_file = Path(file).with_name(".sync-refresh-seen.json")
    if initialized is not None:
        initialized = set(initialized) | set(read_json(seen_file, []))
    plan = dict(plan)
    retired = plan.pop("__trash__", [])
    trash_ids = [assets[f"/import/{year}/{path}"]["id"] for path in retired
                 if f"/import/{year}/{path}" in assets and not assets[f"/import/{year}/{path}"].get("isTrashed")]
    for offset in range(0, len(trash_ids), 500):
        api.call("DELETE", "assets", {"ids": trash_ids[offset:offset + 500], "force": False})
    resolved, restored = {}, set()
    for relative, values in plan.items():
        path = f"/import/{year}/{relative}"
        if path not in assets:
            raise SyncError(f"Reconciled asset not imported yet: {relative!r}")
        asset = assets[path]
        if asset.get("isTrashed"):
            api.call("POST", "trash/restore/assets", {"ids": [asset["id"]]})
            restored.add(asset["id"])
        resolved[relative] = asset["id"]
    # The initial library scan already extracts newly imported media. Only
    # retained/reappearing assets need a second native refresh. This matters for
    # a first import of thousands of photos and videos.
    ids = [identity for identity in resolved.values()
           if initialized is None or identity in initialized or identity in restored]
    for offset in range(0, len(ids), 500):
        api.call("POST", "assets/jobs", {"assetIds": ids[offset:offset + 500], "name": "refresh-metadata"})
    api.wait()
    for relative, identity in resolved.items():
        desired = plan[relative]
        if not desired and initialized is not None and identity not in initialized and identity not in restored:
            continue
        asset = api.call("GET", "assets/" + identity)
        if "tags" in desired:
            wanted = set(desired["tags"])
            present = {t["value"]: t["id"] for t in asset.get("tags", [])}
            for tag in present.keys() - wanted:
                response = api.call("DELETE", f"tags/{present[tag]}/assets", {"ids": [identity]})
                if not response or not all(r["success"] for r in response):
                    raise SyncError("Immich did not remove every requested tag")
            if wanted - present.keys():
                tags = api.call("PUT", "tags", {"tags": sorted(wanted - present.keys())})
                for tag in tags:
                    response = api.call("PUT", f"tags/{tag['id']}/assets", {"ids": [identity]})
                    if not response or not all(r["success"] for r in response):
                        raise SyncError("Immich did not add every requested tag")
            api.call("PUT", "assets/" + identity, {"rating": desired["rating"], "isFavorite": desired["favorite"]})
        else:
            # For an original without an authoritative sidecar, native extraction
            # supplies tags/ratings. Its Favorite tag still controls initialization.
            api.call("PUT", "assets/" + identity, {
                "isFavorite": any(t["value"] == "Favorite" for t in asset.get("tags", []))})
    api.wait()
    # Retain the entire desired plan on any error so partial updates are retriable.
    current_ids = {a["id"] for a in assets.values()}
    atomic_json(seen_file, sorted(((initialized or set()) | set(resolved.values())) & current_ids))
    atomic_json(file, {})


if __name__ == "__main__":
    try:
        refresh(sys.argv[1], Path(sys.argv[2]))
    except (SyncError, OSError, ValueError, KeyError) as exc:
        print(f"Metadata refresh failed: {exc}", file=sys.stderr)
        sys.exit(1)
