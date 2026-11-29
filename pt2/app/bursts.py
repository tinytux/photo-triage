"""Find consecutive same-device photos in an already ordered inbox snapshot."""
from pathlib import Path


def device_for(item, folders):
    serial = item.get("camera_serial")
    if serial:
        return ("serial", serial)
    names = set()
    for source in item["sources"]:
        path = Path(source)
        for folder, name in folders:  # Most specific directory first.
            if path.is_relative_to(folder):
                names.add(name)
                break
    if len(names) == 1:
        return ("folder", names.pop())
    return None


def time_ns(stamp):
    clock, _, fraction = stamp[11:].partition(".")
    hour, minute, second = map(int, clock.split(":"))
    return ((hour * 60 + minute) * 60 + second) * 10**9 + int(fraction[:9].ljust(9, "0"))


def find_bursts(rows, folders):
    groups = []
    members = []
    previous_key = None
    first = previous = 0

    def finish_run():
        if len(members) >= 3:
            kind, label = previous_key[1]
            groups.append({"ids": members, "device": label if kind == "folder" else "Same camera"})

    for item in rows:
        device = None
        if item["kind"] == "photo" and item["date_source"] == "DateTimeOriginal" and item["version"] >= 2 and "T" in item["captured"]:
            device = device_for(item, folders)
        key = (item["captured"][:10], device) if device else None
        now = time_ns(item["captured"]) if key else 0
        if not key or key != previous_key or now - previous > 2_000_000_000 or now - first > 10_000_000_000:
            finish_run()
            members = []
            first = now
        if key:
            members.append(item["id"])
        previous, previous_key = now, key
    finish_run()
    return groups
