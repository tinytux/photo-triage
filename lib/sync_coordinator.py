#!/usr/bin/env python3
"""Workstation coordinator and a framed, stdio Proxmox worker.

The worker holds the existing year lock for the entire connection, including
Immich preparation, transfers and application. SSH transports JSON plus streamed
file bytes; filenames are never interpolated into shell programs.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import uuid
import webbrowser
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from source_sync import (Conflict, LocalStore, SyncError, YEAR, MEDIA, atomic_json, bundles,
                         describe, file_paths, flatten, import_candidates, inventory,
                         merge, read_json, rejected, remember_content, safe_path, same_entry,
                         scan_sources, signature, refresh_known_locations, filename_year, list_files, fsync_dir)
from sync_metadata import refresh_plan, xmp_values


def say(message):
    print(message, file=sys.stderr, flush=True)


def load_config(path, tool):
    config = read_json(path)
    if not isinstance(config, dict) or config.get("version") != 1:
        raise SyncError("Sync configuration must be a version 1 JSON object")
    config = copy.deepcopy(config)
    config["timestamp_timezone"] = config.get("timestamp_timezone", "UTC")
    try:
        ZoneInfo(config["timestamp_timezone"])
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise SyncError("timestamp_timezone must be a valid IANA timezone") from exc
    if not isinstance(config.get("sources"), list) or not config["sources"]:
        raise SyncError("Configure at least one named source")
    ids = set()
    for source in config["sources"]:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", source.get("id", "")) or source["id"] in ids:
            raise SyncError("Source IDs must be unique letters, numbers, underscores or hyphens")
        ids.add(source["id"])
        source["path"] = str(Path(source["path"]).absolute())
    for key, default in (("archive_root", "/srv/media/sync"),
                         ("state_root", str(Path(tool) / "snapshots" / ".source-sync"))):
        config[key] = str(Path(config.get(key, default)).resolve())
    # Source symlinks are rejected rather than resolving an alias into a writable
    # output. The archive/state may have intentional symlinked storage roots.
    roots = [Path(s["path"]) for s in config["sources"]] + [Path(config["archive_root"]), Path(config["state_root"])]
    for root in roots:
        safe_path(root, "check")
        if root == Path("/"):
            raise SyncError("Filesystem root cannot be a sync storage root")
    for i, root in enumerate(roots):
        for other in roots[i + 1:]:
            if root == other or root in other.parents or other in root.parents:
                raise SyncError(f"Sync roots must not overlap: {root} and {other}")
    archive = Path(config["archive_root"])
    if not archive.is_dir() or not os.access(archive, os.R_OK | os.X_OK):
        raise SyncError(f"Published archive root is unavailable: {archive}; check its mount before syncing")
    remote = config.get("remote")
    if remote:
        if not re.fullmatch(r"[A-Za-z0-9_.@:-]+", remote.get("host", "")) or remote["host"].startswith("-"):
            raise SyncError("Invalid SSH host")
        if not isinstance(remote.get("container"), int) or remote["container"] <= 0:
            raise SyncError("Configure the Proxmox container number")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*", remote.get("user", "photo-triage")):
            raise SyncError("Invalid remote service user")
        for key, default in (("tool_root", "/opt/photo-triage"), ("working_root", "/srv/photos")):
            remote[key] = str(Path(remote.get(key, default)))
            if not remote[key].startswith("/") or ".." in Path(remote[key]).parts:
                raise SyncError(f"Remote {key} must be absolute")
        if not isinstance(remote.get("ssh_options", []), list) or not all(isinstance(x, str) for x in remote.get("ssh_options", [])):
            raise SyncError("ssh_options must be an argument array")
    else:
        config["working_root"] = str(Path(config["working_root"]).resolve())
        working = Path(config["working_root"])
        for root in roots:
            if working == root or working in root.parents or root in working.parents:
                raise SyncError("Working root overlaps source/archive/state")
    return config


class LimitedReader:
    def __init__(self, stream, count):
        self.stream, self.remaining = stream, count

    def read(self, count=-1):
        if self.remaining == 0:
            return b""
        count = min(self.remaining, count if count >= 0 else self.remaining)
        data = self.stream.read(count)
        if not data:
            raise SyncError("Transfer interrupted before the advertised file size")
        self.remaining -= len(data)
        return data


class Worker:
    def __init__(self, root, tool, year, readonly=False):
        self.root, self.tool, self.year = Path(root), Path(tool), year
        self.readonly = readonly
        self.year_state = (self.tool / "snapshots" / year).resolve()
        self.store = LocalStore(self.root / year, self.year_state / ".sync-files")
        self.refresh_file = self.year_state / ".sync-refresh.json"
        self.managed_file = self.year_state / ".sync-managed.json"

    def shell(self, function, *args):
        functions = {"stack_activity", "sync_prepare_year", "cmd_start", "cmd_stop", "cmd_status", "cmd_review",
                     "cmd_restore", "cmd_snapshot", "cmd_snapshots", "cmd_rescan", "cmd_sync_favorites", "cmd_down",
                     "cmd_logs", "sync_commit_year"}
        if function not in functions:
            raise SyncError("Unsupported worker action")
        env = dict(os.environ, PHOTO_TRIAGE_SYNC_WORKER="1")
        command = ['bash', '-c', 'source "$1/photo-triage.sh"; shift; "$@"', 'photo-triage-worker',
                   str(self.tool), function, self.year, *args]
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=sys.stderr, text=True, cwd=self.tool)
        if result.returncode:
            if result.stdout:
                say(result.stdout.rstrip())
            raise SyncError(f"Worker action {function} failed ({result.returncode})")
        return result.stdout

    def dispatch(self, request):
        method = request["method"]
        if self.readonly and method not in ("inventory", "status", "catalog", "paths", "read"):
            raise SyncError("Read-only worker refuses mutations")
        if method == "inventory":
            return self.store.inventory()
        if method == "paths":
            return {year.name: list_files(year) for year in sorted(self.root.glob('[0-9][0-9][0-9][0-9]'))
                    if year.is_dir()}
        if method == "missing":
            missing = []
            for digest in request["digests"]:
                path = self.store.blob_path(digest)
                if not path.exists():
                    missing.append(digest)
                elif describe(path)["sha256"] != digest:
                    raise SyncError(f"Corrupt staged worker blob: {digest}")
            return missing
        if method == "catalog":
            catalog = {}
            for year in sorted(self.root.glob("[0-9][0-9][0-9][0-9]")):
                catalog[year.name] = {p: b for p, b in bundles(inventory(year)).items() if b["media"]}
            return catalog
        if method == "status":
            activity = self.shell("stack_activity").strip()
            return {"activity": activity, "managed": read_json(self.managed_file, {}),
                    "workflow": read_json(self.year_state / ".workflow.json", {})}
        if method == "prepare":
            marker = read_json(self.managed_file, {})
            if marker.get("applying"):
                raise SyncError("Interrupted synchronization must resume before preparing Immich")
            output = self.shell("sync_prepare_year", str(self.root))
            atomic_json(self.managed_file, dict(marker, published=False))
            return output
        if method == "begin":
            marker = read_json(self.managed_file, {})
            if marker.get("applying") not in (None, request["transaction"]):
                raise SyncError("Another synchronization is pending on this worker")
            atomic_json(self.managed_file, dict(marker, applying=request["transaction"], published=False))
            return None
        if method == "apply":
            self.store.apply(request["transaction"], request["before"], request["after"])
            retired_file = self.year_state / ".sync-retired.json"
            retired = read_json(retired_file, {})
            for path in request["before"].keys() - request["after"].keys():
                retired[path] = {"transaction": request["transaction"], "sha256": request["before"][path]["sha256"]}
            for path in request["after"]:
                retired.pop(path, None)
            atomic_json(retired_file, retired)
            plan = refresh_plan(self.store.root, request["before"], request["after"], read_json(self.refresh_file, {}))
            atomic_json(self.refresh_file, plan)
            return None
        if method == "add-apply":
            marker = read_json(self.managed_file, {})
            if marker.get('applying') != request['transaction']:
                raise SyncError('Addition transaction is not active')
            for path, entry in sorted(request['files'].items()):
                target = safe_path(self.store.root, path)
                if target.exists():
                    if not same_entry(describe(target), entry):
                        raise SyncError(f'Addition destination changed: {path!r}')
                else:
                    self.store.add_blob(path, entry)
            return None
        if method == "end":
            marker = read_json(self.managed_file, {})
            if marker.get("applying") not in (None, request["transaction"]):
                raise SyncError("Transaction differs from worker marker")
            atomic_json(self.managed_file, dict(marker, applying=None))
            return None
        if method == "commit":
            marker = read_json(self.managed_file, {})
            if marker.get("applying"):
                raise SyncError("Cannot finish an incomplete transfer")
            output = self.shell("sync_commit_year", "--cleanup" if request.get("cleanup") else "--keep")
            atomic_json(self.managed_file, dict(marker, published=True))
            return output
        if method == "command":
            allowed = {"start": "cmd_start", "stop": "cmd_stop", "status": "cmd_status", "review": "cmd_review",
                       "snapshot": "cmd_snapshot", "snapshots": "cmd_snapshots", "rescan": "cmd_rescan",
                       "sync-favorites": "cmd_sync_favorites", "down": "cmd_down", "restore": "cmd_restore"}
            command = request["command"]
            if command not in allowed:
                raise SyncError("Unsupported managed command")
            args = request.get("args", [])
            if command == "start":
                args = ["--root", str(self.root)]
            return self.shell(allowed[command], *args)
        raise SyncError(f"Unknown worker method: {method}")


def worker_main(args):
    if not YEAR.fullmatch(args.year):
        raise SyncError("Invalid year")
    worker = Worker(Path(args.root).resolve(), Path(args.tool).resolve(), args.year, args.readonly)
    with contextlib.ExitStack() as stack:
        if not args.readonly:
            worker.year_state.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context(open(worker.year_state / ".workflow.lock", "a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError(f"Another operation is working on {args.year}") from None
        incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
        for line in incoming:
            try:
                request = json.loads(line)
                method = request["method"]
                if method == "read":
                    path = safe_path(worker.store.root, request["path"])
                    entry = describe(path)
                    if entry["sha256"] != request["sha256"]:
                        raise SyncError("Working file changed before transfer")
                    outgoing.write(json.dumps({"ok": True, "size": entry["size"]}).encode() + b"\n")
                    outgoing.flush()
                    with open(path, "rb") as source:
                        shutil.copyfileobj(LimitedReader(source, entry["size"]), outgoing, 1024 * 1024)
                    outgoing.flush()
                    continue
                if method == "blob":
                    if args.readonly:
                        raise SyncError("Read-only worker refuses uploads")
                    reader = LimitedReader(incoming, request["entry"]["size"])
                    # Always consume the framed body, including cached blobs.
                    target = worker.store.blob_path(request["entry"]["sha256"])
                    if target.exists():
                        while reader.read(1024 * 1024):
                            pass
                        if not same_entry(describe(target), request["entry"]):
                            raise SyncError("Corrupt worker blob")
                    else:
                        worker.store.receive(reader, request["entry"])
                    result = None
                else:
                    result = worker.dispatch(request)
                outgoing.write(json.dumps({"ok": True, "result": result}).encode() + b"\n")
                outgoing.flush()
            except Exception as exc:
                outgoing.write(json.dumps({"ok": False, "error": str(exc)}).encode() + b"\n")
                outgoing.flush()
                # Protocol alignment is not assured after an interrupted body.
                return 1
    return 0


class Client:
    def __init__(self, config, tool, year, readonly=False):
        remote = config.get("remote")
        if remote:
            command = ["pct", "exec", str(remote["container"]), "--", "runuser", "-u",
                       remote.get("user", "photo-triage"), "--", "python3", "-B",
                       remote["tool_root"] + "/lib/sync_coordinator.py", "--worker", "--root",
                       remote["working_root"], "--tool", remote["tool_root"], "--year", year]
            if readonly:
                command.append("--readonly")
            command = ["ssh", *remote.get("ssh_options", []), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                       "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", remote["host"], shlex.join(command)]
        else:
            command = [sys.executable, "-B", str(Path(__file__).resolve()), "--worker", "--root", config["working_root"],
                       "--tool", str(tool), "--year", year]
            if readonly:
                command.append("--readonly")
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.stdin.close()
        self.process.stdout.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=10)

    def send(self, request):
        self.process.stdin.write(json.dumps(request).encode() + b"\n")
        self.process.stdin.flush()

    def response(self):
        line = self.process.stdout.readline()
        if not line:
            raise SyncError("Worker connection closed; verify SSH access and the deployed coordinator")
        response = json.loads(line)
        if not response.get("ok"):
            raise SyncError(response.get("error", "Worker failed"))
        return response

    def call(self, method, **data):
        self.send(dict(data, method=method))
        return self.response().get("result")

    def fetch(self, path, entry, store):
        self.send({"method": "read", "path": path, "sha256": entry["sha256"]})
        response = self.response()
        reader = LimitedReader(self.process.stdout, response["size"])
        if response["size"] != entry["size"]:
            raise SyncError("Worker returned a different file size")
        store.receive(reader, entry)
        while reader.read(1024 * 1024):
            pass

    def upload(self, entry, store):
        self.send({"method": "blob", "entry": entry})
        with open(store.blob_path(entry["sha256"]), "rb") as source:
            shutil.copyfileobj(source, self.process.stdin, 1024 * 1024)
        self.process.stdin.flush()
        self.response()


class Coordinator:
    def __init__(self, config, tool, client_factory=Client):
        self.config, self.tool = config, Path(tool)
        self.directory = Path(config["state_root"])
        self.archive = Path(config["archive_root"])
        self.client_factory = client_factory
        self.verify_source_hashes = False
        self.state_file = self.directory / "state.json"
        self.state = read_json(self.state_file, {"version": 1, "known": {}, "years": {}, "assignments": {}, "sources": {}})
        if self.state.get("version") != 1:
            raise SyncError("Unsupported source-sync state version")
        binding = {"archive_root": config["archive_root"], "remote": config.get("remote"),
                   "working_root": config.get("working_root")}
        if self.state.get("binding", binding) != binding:
            raise SyncError("Sync destinations changed; use a separate state_root for a different archive/worker")
        self.state["binding"] = binding
        for source in config["sources"]:
            saved = self.state["sources"].get(source["id"])
            if saved is not None and saved != source["path"]:
                raise SyncError(f"Source ID {source['id']} already belongs to {saved}; use a new ID")
            self.state["sources"][source["id"]] = source["path"]
        self.cache = read_json(self.directory / "source-cache.json", {})

    def pending_file(self, year):
        return self.directory / (year + ".pending.json")

    def add_pending_file(self, year):
        return self.directory / (year + '.add.pending.json')

    def assert_no_pending_add(self, year):
        pending = sorted(self.directory.glob('????.add.pending.json'))
        if pending:
            pending_year = pending[0].name[:4]
            raise SyncError(f'An addition is unfinished for {pending_year}; retry add {pending_year} first')

    def scan(self):
        say("Checking both configured source collections (first content scan can take a while)...")
        items, warnings, unknown = scan_sources(self.config["sources"], self.cache, self.state["assignments"],
                                                timestamp_timezone=self.config.get("timestamp_timezone", "UTC"),
                                                verify_hashes=self.verify_source_hashes)
        known_keys = {i["key"] for i in items if i["entry"]["sha256"] in self.state["known"]}
        unknown = [u for u in unknown if u["source"] + ":" + u["path"] not in known_keys]
        for warning in warnings:
            say(warning)
        for item in unknown:
            say(f"Unresolved year: {item['source']} {item['path']!r}; use assign-year")
        return items, warnings, unknown

    def unresolved(self):
        """List unresolved paths from the latest scan without modifying state."""
        if not (self.directory / "source-cache.json").exists():
            say("No source scan has been recorded yet.")
            return
        count = 0
        for key, item in sorted(self.cache.items()):
            source, relative = key.split(":", 1)
            digest = item["entry"]["sha256"]
            assignment = self.state["assignments"].get(key)
            cached_year = item.get("year")
            timezone_name = self.config.get("timestamp_timezone", "UTC")
            if item.get("timestamp_timezone") not in (None, timezone_name):
                cached_year = None
            if (cached_year or filename_year(Path(relative).name, relative, timezone_name) or digest in self.state["known"] or
                    (assignment and assignment["sha256"] == digest)):
                continue
            print(json.dumps({"source": source, "path": relative}, ensure_ascii=True))
            count += 1
        say(f"{count} unresolved source paths from the latest scan.")

    def catalog(self, worker):
        for year in sorted(self.archive.glob("[0-9][0-9][0-9][0-9]")):
            for bundle in bundles(inventory(year)).values():
                remember_content(self.state, year.name, bundle)
        for year, records in worker.call("catalog").items():
            for bundle in records.values():
                remember_content(self.state, year, bundle)

    def stage(self, worker, store, before_a, before_w, after):
        by_digest_a = {e["sha256"]: p for p, e in before_a.items()}
        by_digest_w = {e["sha256"]: p for p, e in before_w.items()}
        for path, entry in after.items():
            if same_entry(entry, before_a.get(path)) and same_entry(entry, before_w.get(path)):
                continue
            digest = entry["sha256"]
            if store.blob_path(digest).exists():
                if not same_entry(describe(store.blob_path(digest)), entry):
                    raise SyncError("Corrupt coordinator blob")
            elif digest in by_digest_a:
                store.cache_file(safe_path(store.root, by_digest_a[digest]), entry)
            elif digest in by_digest_w:
                worker.fetch(by_digest_w[digest], entry, store)
            else:
                raise SyncError(f"No stable copy available for {path!r}")
        # Validate metadata before a transaction can modify either collection.
        old = bundles(before_w)
        for path, bundle in bundles(after).items():
            if not bundle["media"] or signature(old.get(path)) == signature(bundle):
                continue
            values = []
            for companion, entry in file_paths(bundle).items():
                if companion == path:
                    continue
                cached = store.blob_path(entry["sha256"])
                if not cached.exists():
                    if companion in before_a and same_entry(before_a[companion], entry):
                        store.cache_file(safe_path(store.root, companion), entry)
                    else:
                        worker.fetch(companion, entry, store)
                values.append(xmp_values(cached))
            if len(values) == 2 and values[0] != values[1]:
                raise SyncError(f"Conflicting XMP conventions for {path!r}; no destination files changed")

    def resume(self, year, worker):
        pending = read_json(self.pending_file(year))
        if pending is None:
            return False
        say(f"Resuming {pending['kind']} transaction {pending['id']} for {year}...")
        store = LocalStore(self.archive / year, self.directory / "archive" / year)
        worker.call("begin", transaction=pending["id"])
        required = {e["sha256"]: e for p, e in pending["after"].items()
                    if not same_entry(pending["before_w"].get(p), e)}
        missing = worker.call("missing", digests=list(required))
        upload_count = len(missing)
        if len(required) > upload_count:
            say(f"Reusing {len(required) - upload_count} verified files already staged on the worker.")
        for number, digest in enumerate(missing, 1):
            entry = required[digest]
            worker.upload(entry, store)
            if number % 100 == 0 or number == upload_count:
                say(f"Transferred {number}/{upload_count} files to the working collection.")
        worker.call("apply", transaction=pending["id"], before=pending["before_w"], after=pending["after"])
        if pending["kind"] == "publish":
            store.apply(pending["id"], pending["before_a"], pending["after"])
        worker.call("end", transaction=pending["id"])
        # Keep the coordinator journal until remote completion/cleanup succeeds.
        atomic_json(self.state_file, pending["state"])
        self.state = pending["state"]
        if pending["kind"] == "publish":
            output = worker.call("commit", cleanup=pending["cleanup"])
            if output:
                say(output.rstrip())
        self.pending_file(year).unlink()
        return True

    def synchronize(self, year, kind, dry_run=False, cleanup=False, worker=None):
        self.assert_no_pending_add(year)
        state_before, cache_before = copy.deepcopy(self.state), copy.deepcopy(self.cache)
        try:
            return self._synchronize(year, kind, dry_run, cleanup, worker)
        except BaseException:
            # The guide reuses this object. A failed plan must not turn uncommitted
            # candidates into remembered imports/deletions on the next attempt.
            self.state = read_json(self.state_file, state_before)
            self.cache = read_json(self.directory / "source-cache.json", cache_before)
            raise
        finally:
            if dry_run:
                self.state, self.cache = state_before, cache_before

    def _synchronize(self, year, kind, dry_run=False, cleanup=False, worker=None):
        if not self.archive.is_dir() or not os.access(self.archive, os.R_OK | os.X_OK):
            raise SyncError("Published archive root is unavailable; refusing to interpret this as photo deletion")
        saved = self.state["years"].get(year, {}).get("entities", {})
        if any(e.get("a") for e in saved.values()) and not (self.archive / year).is_dir():
            raise SyncError(f"Published year {year} is unavailable; restore its folder/mount before syncing")
        if worker is None:
            with self.client_factory(self.config, self.tool, year, readonly=dry_run) as client:
                return self._synchronize(year, kind, dry_run, cleanup, client)
        if self.pending_file(year).exists():
            if dry_run:
                say(f"{year} has an interrupted transaction; rerun without --dry-run to resume it")
                return
            previous_kind = read_json(self.pending_file(year))["kind"]
            self.resume(year, worker)
            if previous_kind == kind:
                return
        status = worker.call("status")
        if kind == "import" and status["activity"] == "active" and not dry_run:
            raise SyncError("Pause the year before importing; Start reuses an already running session")
        if status["activity"] == "unavailable":
            raise SyncError("Cannot inspect the working stack")
        # A replaced or unmounted worker must not turn an entire saved year into
        # rejections. Check before prepare creates the missing year directory.
        active_paths = {e["w"]["path"] for e in saved.values()
                        if e.get("w") and e["w"]["media"] and not rejected(e["w"])}
        if active_paths:
            paths = set(worker.call("paths").get(year, []))
            expected = active_paths | {".deleted/" + path for path in active_paths}
            if not paths.intersection(expected):
                raise SyncError(f"Working year {year} is missing or empty of known photos; restore it from the published archive before syncing")
        if not dry_run:
            output = worker.call("prepare")
            if output:
                say(output.rstrip())
        else:
            say("Dry run: no files or database state will change; pending Immich edits have not been exported.")
        before_a = inventory(self.archive / year)
        before_w = worker.call("inventory")
        previous = self.state["years"].get(year, {})
        resolutions = read_json(self.directory / (year + ".resolutions.json"), {})
        try:
            entities, desired = merge(previous.get("entities", {}), before_a, before_w, resolutions)
            # Preserve historical original hashes before recording edited versions.
            for entity in entities.values():
                hashes = set(entity.get("hashes", []))
                for key in ("a", "w", "last"):
                    remember_content(self.state, year, entity.get(key))
                    bundle = entity.get(key)
                    if bundle and bundle["media"]:
                        hashes.add(bundle["files"]["original"]["sha256"])
                entity["hashes"] = sorted(hashes)
            store = LocalStore(self.archive / year, self.directory / "archive" / year)
            warnings, unknown, added = [], [], 0
            if kind == "import":
                self.catalog(worker)
                items, warnings, unknown = self.scan()
                try:
                    added, deferred = import_candidates(self.state, year, entities, desired, items,
                                                        None if dry_run else store)
                except Conflict as exc:
                    for conflict in exc.conflicts:
                        say(json.dumps(conflict, ensure_ascii=True))
                    raise
                warnings.extend(deferred)
                for warning in deferred:
                    say(warning)
            after = flatten(desired)
        except Conflict as exc:
            if not dry_run:
                atomic_json(self.directory / (year + ".conflicts.json"), exc.conflicts)
            for conflict in exc.conflicts:
                say(json.dumps(conflict, ensure_ascii=True))
            raise
        for identity, entity in entities.items():
            entity["w"] = desired[identity]
            if kind == "publish":
                entity["a"] = desired[identity]
                entity.pop("missing_a", None)
                entity.pop("missing_w", None)
            remember_content(self.state, year, desired[identity] or entity.get("last"))
        self.state["years"][year] = {"entities": entities, "finished": kind == "publish",
                                    "last_scan_incomplete": bool(warnings) if kind == "import" else previous.get("last_scan_incomplete", False),
                                    "unresolved": unknown if kind == "import" else previous.get("unresolved", [])}
        refresh_known_locations(self.state)
        changes_w = sum(not same_entry(before_w.get(p), after.get(p)) for p in before_w.keys() | after.keys())
        changes_a = sum(not same_entry(before_a.get(p), after.get(p)) for p in before_a.keys() | after.keys()) if kind == "publish" else 0
        say(f"{year}: {added} new media; {changes_w} working-file changes; {changes_a} publication changes.")
        if dry_run:
            targets = [("working", before_w)] + ([("archive", before_a)] if kind == "publish" else [])
            for label, before in targets:
                for path in sorted(before.keys() | after.keys()):
                    if not same_entry(before.get(path), after.get(path)):
                        action = "add" if path not in before else "remove" if path not in after else "update"
                        say(f"  {label} {action}: {path!r}")
            return
        self.stage(worker, store, before_a, before_w, after)
        pending = {"id": uuid.uuid4().hex, "kind": kind, "before_a": before_a, "before_w": before_w,
                   "after": after, "state": self.state, "cleanup": cleanup}
        atomic_json(self.pending_file(year), pending)
        atomic_json(self.directory / "source-cache.json", self.cache)
        self.resume(year, worker)
        for suffix in ("conflicts", "resolutions"):
            (self.directory / (year + "." + suffix + ".json")).unlink(missing_ok=True)

    def start(self, year, browser=False):
        if not self.add_pending_file(year).exists():
            self.assert_no_pending_add(year)
        with self.client_factory(self.config, self.tool, year) as worker:
            if self.add_pending_file(year).exists():
                self.resume_add(year, worker)
            if self.pending_file(year).exists():
                self.resume(year, worker)
            status = worker.call("status")
            if status["activity"] != "active":
                self.synchronize(year, "import", worker=worker)
            output = worker.call("command", command="start")
            if output:
                print(output, end="")
        if browser:
            self.open_browser(year)

    def resume_add(self, year, worker):
        journal_path = self.add_pending_file(year)
        pending = read_json(journal_path)
        if pending is None:
            return False
        activity = worker.call('status')['activity']
        if activity == 'unavailable':
            raise SyncError(f'Cannot inspect the {year} stack')
        if activity != 'active':
            output = worker.call('command', command='start')
            if output:
                print(output, end='')
        say(f"Resuming add transaction {pending['id']} for {year}...")
        store = LocalStore(self.archive / year, self.directory / 'archive' / year)
        worker.call('begin', transaction=pending['id'])
        required = {entry['sha256']: entry for entry in pending['files'].values()}
        missing = worker.call('missing', digests=list(required))
        for number, digest in enumerate(missing, 1):
            worker.upload(required[digest], store)
            if number % 100 == 0 or number == len(missing):
                say(f'Transferred {number}/{len(missing)} files to the working collection.')
        worker.call('add-apply', transaction=pending['id'], files=pending['files'])
        atomic_json(self.state_file, pending['state'])
        atomic_json(self.directory / 'source-cache.json', pending['cache'])
        self.state, self.cache = pending['state'], pending['cache']
        output = worker.call('command', command='rescan')
        if output:
            print(output, end='')
        worker.call('end', transaction=pending['id'])
        journal_path.unlink()
        fsync_dir(journal_path.parent)
        return True

    def add(self, year, dry_run=False):
        """Import new source media without reconciling or changing Immich Trash."""
        if not self.add_pending_file(year).exists():
            self.assert_no_pending_add(year)
        pending_full = sorted(self.directory.glob('????.pending.json'))
        if pending_full:
            raise SyncError(f'Finish the interrupted synchronization for {pending_full[0].name[:4]} before adding files')
        with self.client_factory(self.config, self.tool, year, readonly=dry_run) as worker:
            if self.add_pending_file(year).exists():
                if dry_run:
                    raise SyncError(f'An addition is unfinished; retry add {year} without --dry-run')
                self.resume_add(year, worker)
                return
            status = worker.call('status')
            if status['activity'] != 'active':
                raise SyncError(f'Start {year} before adding files; add keeps the current session running')
            if status.get('managed', {}).get('applying'):
                raise SyncError('A worker transaction is already pending')
            previous = self.state['years'].get(year)
            if previous is None:
                raise SyncError('A full managed import is required before the first add')
            if any(e.get('a') for e in previous.get('entities', {}).values()) and not (self.archive / year).is_dir():
                raise SyncError(f'Published year {year} is unavailable; restore its folder or mount')
            # A full import populates the historical hash catalog. Refuse an
            # add-only import if unfamiliar files appeared since then: otherwise
            # a renamed duplicate could escape detection.
            indexed = {}
            def reserve(y, path):
                indexed.setdefault(y, set()).add(path)
                if path.startswith('.deleted/'):
                    indexed[y].add(path[len('.deleted/'):])
                else:
                    indexed[y].add('.deleted/' + path)
            for digest, record in self.state['known'].items():
                if record.get('year') and record.get('path'):
                    reserve(record['year'], record['path'])
            for y, data in self.state['years'].items():
                for entity in data.get('entities', {}).values():
                    for side in ('a', 'w', 'last', 'missing_a', 'missing_w'):
                        bundle = entity.get(side)
                        if bundle and bundle['media']:
                            reserve(y, bundle['path'])
            working_paths = worker.call('paths')
            archive_paths = {p.name: list_files(p) for p in sorted(self.archive.glob('[0-9][0-9][0-9][0-9]'))
                             if p.is_dir()}
            if year not in working_paths:
                raise SyncError(f'Working year {year} is unavailable')
            for label, collections in (('working', working_paths), ('archive', archive_paths)):
                for y, paths in collections.items():
                    for path in paths:
                        if Path(path).suffix.lower() in MEDIA and path not in indexed.get(y, set()):
                            raise SyncError(f'Unindexed {label} media {y}/{path}; run full reconciliation before add')
            state_before, cache_before = copy.deepcopy(self.state), copy.deepcopy(self.cache)
            try:
                items, warnings, unknown = self.scan()
                # The current database may have newly trashed a known primary
                # without updating the durable rejection index yet. Do not
                # separately introduce an unknown still/video companion until a
                # full reconciliation has recorded that decision.
                groups = {}
                for item in items:
                    key = (item['source'], str(Path(item['relative']).with_suffix('')))
                    groups.setdefault(key, []).append(item)
                deferred_keys = set()
                for group in groups.values():
                    if (any(i['entry']['sha256'] in self.state['known'] for i in group) and
                            any(i['entry']['sha256'] not in self.state['known'] for i in group)):
                        deferred_keys.update(i['key'] for i in group)
                        say(f"Deferred mixed known/new companion group: {group[0]['relative']!r}; use full reconciliation")
                items = [i for i in items if i['key'] not in deferred_keys]
                known_paths = sum(i['entry']['sha256'] in self.state['known'] for i in items)
                say(f'{known_paths} source paths match already catalogued content.')
                entities = copy.deepcopy(previous.get('entities', {}))
                # Reserve every observed destination, including sidecars and
                # trashed paths. Dummy entries are never written or indexed.
                occupied = {str(i): {'path': path, 'media': False,
                                      'files': {'original': {'sha256': 'reserved'}}}
                            for i, path in enumerate(working_paths[year])}
                desired = dict(occupied)
                store = LocalStore(self.archive / year, self.directory / 'archive' / year)
                added, deferred = import_candidates(self.state, year, entities, desired, items,
                                                    None if dry_run else store)
                for warning in deferred:
                    say(warning)
                new_ids = desired.keys() - occupied.keys()
                files = flatten({identity: desired[identity] for identity in new_ids})
                for identity in new_ids:
                    entities[identity]['w'] = copy.deepcopy(desired[identity])
                updated = copy.deepcopy(previous)
                updated.update(entities=entities, finished=False,
                               last_scan_incomplete=bool(warnings or deferred or deferred_keys), unresolved=unknown)
                self.state['years'][year] = updated
                refresh_known_locations(self.state)
                say(f'{year}: {added} new media; {len(files)} files to add; Trash is unchanged.')
                for path in sorted(files):
                    say(f'  add: {path!r}')
                if dry_run:
                    return
                pending = {'id': uuid.uuid4().hex, 'files': files,
                           'state': self.state, 'cache': self.cache}
                atomic_json(self.add_pending_file(year), pending)
                self.resume_add(year, worker)
            finally:
                if dry_run:
                    self.state, self.cache = state_before, cache_before

    def open_browser(self, year):
        url = f"http://{self.config.get('web_host', 'localhost')}:{year}"
        print(url)
        webbrowser.open(url)

    def resolve(self, year, identity, prefer):
        conflicts = read_json(self.directory / (year + ".conflicts.json"), [])
        conflict = next((c for c in conflicts if c.get("id") == identity), None)
        if not conflict or "versions" not in conflict:
            raise SyncError("Select a reported conflict ID; companion/path collisions require correcting the files")
        path = self.directory / (year + ".resolutions.json")
        choices = read_json(path, {})
        choices[identity] = {"versions": conflict["versions"], "prefer": prefer}
        atomic_json(path, choices)
        say("Choice saved for these exact versions. Retry the interrupted command.")


def guide(coordinator):
    if not sys.stdin.isatty():
        raise SyncError("The managed guide needs a terminal; use explicit commands")

    year_cache = None

    def choose_year():
        nonlocal year_cache
        if year_cache is None:
            items, _, _ = coordinator.scan()
            year_cache = sorted({p.name for p in coordinator.archive.glob("[0-9][0-9][0-9][0-9]") if p.is_dir()} |
                                set(coordinator.state["years"]) | {i["year"] for i in items if i["year"]})
        years = year_cache
        while True:
            print("\n" + "\n".join(f"{i + 1}) {year}" for i, year in enumerate(years)) + "\n0) Back")
            choice = input("Year: ").strip()
            if choice == "0":
                return None
            if choice.isdigit() and 1 <= int(choice) <= len(years):
                return years[int(choice) - 1]
            print("Choose a listed year.")

    def worker_command(year, command, args=None):
        with coordinator.client_factory(coordinator.config, coordinator.tool, year) as worker:
            print(worker.call("command", command=command, args=args or []))

    while True:
        print("\n1) Review photos\n2) Publish and recover\n3) Manage the installation\n0) Exit")
        workflow = input("Workflow: ").strip()
        if workflow == "0":
            return
        if workflow not in ("1", "2", "3"):
            continue
        while True:
            if workflow == "1":
                print("\n1) Start/Resume\n2) Open browser\n3) Pause\n4) Add phone photos\n0) Back")
            elif workflow == "2":
                print("\n1) Finish and publish\n2) Review changes\n3) Restore files\n4) Advanced\n0) Back")
            else:
                print("\n1) Inspect year\n2) Pause year\n3) Recreate remote worker\n4) Advanced\n0) Back")
            action = input("Action: ").strip()
            if action == "0":
                break
            if action not in ("1", "2", "3", "4"):
                continue
            try:
                if workflow == "3" and action == "3":
                    from recreate_worker import recreate
                    available = sorted(y for y, state in coordinator.state["years"].items()
                                       if state.get("finished"))
                    print("Published years: " + ", ".join(available))
                    years = input("Years to restore (space separated; Enter cancels): ").split()
                    if not years:
                        continue
                    if any(year not in available for year in years):
                        raise SyncError("Choose published years from the list")
                    remote = coordinator.config.get("remote")
                    if not remote:
                        raise SyncError("Worker recreation requires a Proxmox remote profile")
                    if input(f"Create container {remote['container']} and restore {', '.join(years)}? [y/N] ").lower() not in ("y", "yes"):
                        continue
                    print(recreate(coordinator, years))
                    continue
                year = choose_year()
                if year is None:
                    continue
                if workflow == "1":
                    if action == "1": coordinator.start(year, True)
                    elif action == "2": coordinator.open_browser(year)
                    elif action == "3": worker_command(year, "stop")
                    elif action == "4": coordinator.add(year)
                elif workflow == "2":
                    if action == "1":
                        if input(f"Finish and publish {year}? [y/N] ").lower() in ("y", "yes"):
                            coordinator.synchronize(year, "publish")
                    elif action == "2": worker_command(year, "review")
                    elif action == "3":
                        paths = shlex.split(input("Relative paths to restore (shell quoted; Enter cancels): "))
                        if paths and input(f"Restore {len(paths)} file(s) from the first checkpoint? [y/N] ").lower() in ("y", "yes"):
                            worker_command(year, "restore", ["--yes", "--", *paths])
                    else:
                        print("1) Import preview  2) Publication preview  3) Resolve conflicts  0) Back")
                        advanced = input("Action: ").strip()
                        if advanced in ("1", "2"):
                            coordinator.synchronize(year, "import" if advanced == "1" else "publish", dry_run=True)
                        elif advanced == "3":
                            for conflict in read_json(coordinator.directory / (year + ".conflicts.json"), []):
                                print(json.dumps(conflict, indent=2))
                                if "versions" in conflict:
                                    preferred = input("Keep archive or working version (Enter skips): ").strip()
                                    if preferred in ("archive", "working"):
                                        coordinator.resolve(year, conflict["id"], preferred)
                elif action == "1": worker_command(year, "status")
                elif action == "2": worker_command(year, "stop")
                else:
                    print("1) Take checkpoint  2) List checkpoints  3) Rescan  4) Sync favorites  0) Back")
                    advanced = input("Action: ").strip()
                    command = {"1": "snapshot", "2": "snapshots", "3": "rescan", "4": "sync-favorites"}.get(advanced)
                    if command:
                        worker_command(year, command)
            except (SyncError, OSError, ValueError) as exc:
                say(str(exc))


def main():
    if "--worker" in sys.argv[1:]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--worker", action="store_true")
        parser.add_argument("--root", required=True)
        parser.add_argument("--tool", required=True)
        parser.add_argument("--year", required=True)
        parser.add_argument("--readonly", action="store_true")
        return worker_main(parser.parse_args())
    parser = argparse.ArgumentParser(description="Managed phone imports and Proxmox review")
    parser.add_argument("--config", required=True)
    parser.add_argument("--tool", required=True)
    parser.add_argument("command", nargs="?", default="guide", choices=["guide", "start", "add", "import", "publish", "finish", "unresolved",
                        "open", "stop", "down", "status", "review", "restore", "snapshot", "snapshots", "rescan",
                        "sync-favorites", "assign-year", "resolve", "stop-all"])
    parser.add_argument("year", nargs="?")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify-source-hashes", action="store_true",
                        help="reread all phone files instead of reusing cached hashes")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--root")
    parser.add_argument("--source")
    parser.add_argument("--path")
    parser.add_argument("--asset")
    parser.add_argument("--prefer", choices=["archive", "working"])
    parser.add_argument("--session", action="store_true")
    parser.add_argument("--snapshot")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args()
    if args.dry_run and args.command not in ("add", "import", "publish", "finish"):
        raise SyncError("--dry-run is supported only for add, import, publish and finish")
    if args.cleanup and args.command not in ("publish", "finish"):
        raise SyncError("--cleanup is supported only after successful publication")
    if args.verify_source_hashes and args.command not in ("start", "add", "import"):
        raise SyncError("--verify-source-hashes is supported only for start, add and import")
    config = load_config(args.config, args.tool)
    if args.root and str(Path(args.root).resolve()) != config["archive_root"]:
        raise SyncError("--root differs from the managed archive_root; edit the profile deliberately")
    if args.command not in ("guide", "stop-all", "unresolved") and not YEAR.fullmatch(args.year or ""):
        raise SyncError("A four-digit year is required")
    with contextlib.ExitStack() as stack:
        if not args.dry_run and args.command != "unresolved":
            directory = Path(config["state_root"])
            directory.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context(open(directory / ".lock", "a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SyncError("Another managed operation is running") from None
        coordinator = Coordinator(config, args.tool)
        coordinator.verify_source_hashes = args.verify_source_hashes
        if args.command in ('assign-year', 'resolve'):
            coordinator.assert_no_pending_add(args.year)
        if args.command == "guide":
            guide(coordinator)
        elif args.command == "unresolved":
            coordinator.unresolved()
        elif args.command == "start":
            coordinator.start(args.year, args.open)
        elif args.command == "add":
            coordinator.add(args.year, args.dry_run)
        elif args.command in ("import", "publish", "finish"):
            if args.command == "finish" and not args.yes and not args.dry_run:
                if not sys.stdin.isatty():
                    raise SyncError("Noninteractive Finish requires --yes")
                if input(f"Finish and publish {args.year}? [y/N] ").lower() not in ("y", "yes"):
                    return 0
            coordinator.synchronize(args.year, "import" if args.command == "import" else "publish", args.dry_run, args.cleanup)
        elif args.command == "assign-year":
            source = next((s for s in config["sources"] if s["id"] == args.source), None)
            if not source or not args.path:
                raise SyncError("Usage: assign-year YEAR --source ID --path RELATIVE_PATH")
            entry = describe(safe_path(Path(source["path"]), args.path))
            coordinator.state["assignments"][args.source + ":" + args.path] = {"year": args.year, "sha256": entry["sha256"]}
            atomic_json(coordinator.state_file, coordinator.state)
        elif args.command == "resolve":
            if not args.asset or not args.prefer:
                raise SyncError("Usage: resolve YEAR --asset CONFLICT_ID --prefer archive|working")
            coordinator.resolve(args.year, args.asset, args.prefer)
        elif args.command == "open":
            coordinator.open_browser(args.year)
        elif args.command == "stop-all":
            years = set(coordinator.state["years"]) | {p.name for p in coordinator.archive.glob("[0-9][0-9][0-9][0-9]")}
            for year in sorted(years):
                with Client(config, args.tool, year) as worker:
                    print(worker.call("command", command="stop"))
        else:
            extra = []
            if args.session:
                extra.append("--session")
            if args.snapshot:
                extra += ["--snapshot", args.snapshot]
            if args.overwrite:
                extra.append("--overwrite")
            if args.yes:
                extra.append("--yes")
            if args.paths:
                extra += ["--", *args.paths]
            with Client(config, args.tool, args.year) as worker:
                print(worker.call("command", command=args.command, args=extra))
            if coordinator.pending_file(args.year).exists():
                say("Synchronization/publication is pending; retry import or finish.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SyncError, OSError, ValueError, KeyError, StopIteration) as exc:
        say(f"Source synchronization failed: {exc}")
        sys.exit(1)
