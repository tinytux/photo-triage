"""Possible-duplicate groups: pending photos whose perceptual hash matches another
pending photo or a finalized history receipt (published keeper or rejection).

Matching is independent of capture day, device and burst membership. A match is a
review suggestion only; exact SHA-256 remains the file identity everywhere else.
"""

from .media import PHASH_ALGO


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _order(record):
    return (record["captured"] is None, record["captured"] or "", record["name"], record["id"])


def _area(record):
    return (record.get("width") or 0) * (record.get("height") or 0)


def find_duplicate_groups(rows, history_index, max_hamming):
    """Group pending photos by perceptual similarity.

    rows: pending item records. history_index: list of (phash_int, receipt entry).
    Returns groups sorted by the first duplicate's capture order:
    [{"id", "reference": {...}, "duplicates": [{id, name, captured, width, height, size, dist}]}]
    Only groups containing at least one pending photo and at least one other
    matching node (pending or receipt) are returned.
    """
    pending = [r for r in rows if r.get("phash") and r.get("phash_algo") == PHASH_ALGO and r["kind"] == "photo"]
    if not pending:
        return []
    phash = {r["id"]: int(r["phash"], 16) for r in pending}
    parent = {r["id"]: r["id"] for r in pending}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ids = list(phash)
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            if hamming(phash[ids[i]], phash[ids[j]]) <= max_hamming:
                a, b = find(ids[i]), find(ids[j])
                if a != b:
                    parent[a] = b
    components = {}
    for r in pending:
        components.setdefault(find(r["id"]), []).append(r)

    groups = []
    for members in components.values():
        matches = {}  # receipt id -> (best dist, entry)
        for r in members:
            for entry_phash, entry in history_index:
                dist = hamming(phash[r["id"]], entry_phash)
                if dist <= max_hamming and (entry["id"] not in matches or dist < matches[entry["id"]][0]):
                    matches[entry["id"]] = (dist, entry)
        match_list = sorted(matches.values(), key=lambda m: m[0])
        if len(members) == 1 and not match_list:
            continue
        published = [m for m in match_list if m[1].get("action") == "published"]
        if published:
            dist, entry = published[0]
            year, _, name = (entry.get("path") or "").partition("/")
            reference = {"kind": "published", "hash": entry["id"], "name": entry.get("name") or name,
                         "year": year, "dist": dist,
                         "width": entry.get("width"), "height": entry.get("height")}
            ref_phash = next(p for p, e in history_index if e is entry)
        else:
            ref_record = max(members, key=lambda r: (_area(r),) + _order(r)[1:])
            reference = {"kind": "pending", "hash": ref_record["id"], "name": ref_record["name"],
                         "captured": ref_record["captured"], "dist": 0,
                         "width": ref_record.get("width"), "height": ref_record.get("height")}
            ref_phash = phash[ref_record["id"]]
        duplicates = [{"id": r["id"], "name": r["name"], "captured": r["captured"],
                   "width": r.get("width"), "height": r.get("height"), "size": r.get("size"),
                   "preview": bool(r.get("preview")),
                   "dist": hamming(phash[r["id"]], ref_phash)}
                  for r in sorted(members, key=_order)]
        groups.append({"id": reference["hash"], "reference": reference, "duplicates": duplicates})
    groups.sort(key=lambda g: _order(next(r for r in rows if r["id"] == g["duplicates"][0]["id"])))
    return groups
