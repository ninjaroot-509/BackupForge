"""Disposable recovery exercise. No external paths or network targets."""
import json
import hashlib
import os
import platform
import re
import secrets
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from .models import Destination, Server


def tree_manifest(root):
    """Describe an isolated tree without traversing links or special files."""
    manifest = {}
    def visit(directory_fd, prefix):
        for name in os.listdir(directory_fd):
            relative = (prefix / name).as_posix()
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            try:
                mode = os.fstat(fd).st_mode
                if stat.S_ISDIR(mode):
                    manifest[relative] = ("directory", None)
                    visit(fd, prefix / name)
                elif stat.S_ISREG(mode):
                    digest = hashlib.sha256()
                    while block := os.read(fd, 65536):
                        digest.update(block)
                    manifest[relative] = ("file", digest.hexdigest())
                else:
                    raise RuntimeError("Restore mismatch")
            finally:
                os.close(fd)

    try:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            visit(root_fd, PurePosixPath())
        finally:
            os.close(root_fd)
    except OSError:
        failed = True
    else:
        failed = False
    if failed:
        # Do not retain filesystem paths through an exception context.
        raise RuntimeError("Restore mismatch")
    return manifest


def restic(destination, key, cwd, *args):
    failure = None
    try:
        result = subprocess.run(
            ["restic", "--no-cache", "--json", "-r", destination.directory, *args],
            cwd=cwd, env={"PATH": os.environ["PATH"], "HOME": str(cwd.parent),
                          "RESTIC_PASSWORD": key},
            capture_output=True, check=True, timeout=120,
        )
    except subprocess.CalledProcessError as error:
        failure = subprocess.CalledProcessError(error.returncode, "restic")
    except subprocess.TimeoutExpired as error:
        failure = subprocess.TimeoutExpired("restic", error.timeout)
    if failure is not None:
        # Raise outside the handler so the raw exception is not retained as context.
        raise failure
    if args[0] not in ("backup", "snapshots", "ls"):
        return []
    return [json.loads(line) for line in result.stdout.splitlines()]


def validate_literal_path(path):
    """Reject paths that Restic could interpret as patterns or traversal."""
    if (not isinstance(path, str) or not path.startswith("/")
            or any(part in ("", ".", "..") for part in path[1:].split("/"))
            or any(char in path for char in "*?[]\\")
            or any(ord(char) < 32 or ord(char) == 127 for char in path)):
        raise ValueError("invalid literal restore path")


def preview_literal_file(manifest, path):
    """Summarize one file from a caller-supplied path-to-size manifest.

    The caller is responsible for obtaining a trustworthy manifest. This
    pure preview does not access a repository or authorize restoration.
    """
    validate_literal_path(path)
    if not isinstance(manifest, dict):
        raise ValueError("invalid file manifest")
    for name, size in manifest.items():
        if (not isinstance(name, str) or not name.startswith("/")
                or any(part in ("", ".", "..") for part in name[1:].split("/"))
                or any(ord(char) < 32 or ord(char) == 127 for char in name)):
            raise ValueError("invalid manifest path")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError("invalid file size")
    for name in manifest:
        parts = name.split("/")
        if any("/".join(parts[:i]) in manifest for i in range(2, len(parts))):
            raise ValueError("invalid file manifest")
    if path not in manifest:
        raise ValueError("file absent from manifest")
    return {"files": 1, "bytes": manifest[path]}


@contextmanager
def restore_literal(destination, key, cwd, snapshot, path):
    """Restore one literal snapshot path in a disposable drill.

    Reject Restic pattern syntax before starting the extraction. This helper
    owns a temporary destination and does not authorize a production restore.
    """
    validate_literal_path(path)
    with TemporaryDirectory(prefix="backupforge-restore-") as directory:
        root = Path(directory)
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            raise ValueError("invalid temporary restore directory")
        target = root / "restore"
        try:
            target.mkdir(mode=0o700)
        except FileExistsError as error:
            raise ValueError("restore destination already exists") from error
        restic(destination, key, cwd, "restore", snapshot, "--target", str(target),
               "--include", path)
        if path[1:] not in tree_manifest(target):
            raise RuntimeError("Restore selection missing")
        yield target


def snapshot_matches(response, requested):
    if not isinstance(requested, str) or not re.fullmatch(r"[0-9a-f]{1,64}", requested):
        return False
    if (not isinstance(response, list) or len(response) != 1
            or not isinstance(response[0], list) or len(response[0]) != 1
            or not isinstance(response[0][0], dict)):
        return False
    full_id = response[0][0].get("id")
    return isinstance(full_id, str) and bool(re.fullmatch(r"[0-9a-f]{64}", full_id)) and full_id.startswith(requested)


def exercise(*, report=None):
    """Run the drill and optionally report its path-free outcome.

    restored_files counts observed regular files after a complete inventory,
    even if the manifest differs. None means no complete inventory was made;
    only verified indicates that the complete recovery was validated.
    """
    started = time.monotonic()
    outcome = {"verified": False, "restored_files": None}
    try:
        return _exercise(outcome)
    finally:
        if report is not None:
            report.clear()
            report.update(outcome, duration_seconds=time.monotonic() - started)


def _exercise(outcome):
    host, _ = Server.objects.get_or_create(
        hostname=platform.node(), defaults={"system": platform.system()}
    )
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        source = root / "source"
        source.mkdir()
        dest = Destination.objects.create(server=host, directory=str(root / "repo"))
        key = secrets.token_urlsafe(32)
        restic(dest, key, source, "init")
        expected = secrets.token_bytes(4096)
        (source / "fixture").write_bytes(expected)
        (source / "nested").mkdir()
        (source / "nested" / "fixture").write_bytes(secrets.token_bytes(1024))
        expected_manifest = tree_manifest(source)
        events = restic(dest, key, source, "backup", "fixture", "nested")
        snapshot = next((e["snapshot_id"] for e in events if e.get("snapshot_id")), None)
        if not snapshot:
            raise RuntimeError("Backup did not return a snapshot ID")
        entries = restic(dest, key, source, "ls", snapshot)
        inventory = {}
        for entry in entries:
            if entry.get("struct_type") != "node":
                continue
            path = entry.get("path", "")
            parts = path.split("/")
            if not path.startswith("/") or any(p in ("", ".", "..") for p in parts[1:]):
                raise RuntimeError("Backup inventory mismatch")
            relative = "/".join(parts[1:])
            kind = {"file": "file", "dir": "directory"}.get(entry.get("type"))
            if not kind or relative in inventory:
                raise RuntimeError("Backup inventory mismatch")
            inventory[relative] = kind
        if inventory != {path: item[0] for path, item in expected_manifest.items()}:
            raise RuntimeError("Backup inventory mismatch")
        dest.snapshot = snapshot
        dest.save()
        response = restic(dest, key, source, "snapshots", dest.snapshot)
        if not snapshot_matches(response, dest.snapshot):
            raise RuntimeError("Snapshot mismatch")
        restic(dest, key, source, "check", "--read-data")
        target = root / "restore"
        target.mkdir()
        restic(dest, key, source, "restore", dest.snapshot, "--target", str(target))
        restored_manifest = tree_manifest(target)
        outcome["restored_files"] = sum(kind == "file" for kind, _ in restored_manifest.values())
        if restored_manifest != expected_manifest:
            raise RuntimeError("Restore mismatch")
        dest.verified = True
        dest.save()
        outcome["verified"] = True
        return dest
