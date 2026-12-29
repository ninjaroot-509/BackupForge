"""Disposable recovery exercise. No external paths or network targets."""
import json
import hashlib
import os
import platform
import secrets
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .models import Destination, Server


def tree_manifest(root):
    """Describe an isolated tree without traversing links or special files."""
    manifest = {}
    def fail_walk(error):
        raise error

    for directory, directories, files in os.walk(root, followlinks=False, onerror=fail_walk):
        for name in directories + files:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise RuntimeError("Restore mismatch")
            if path.is_dir():
                manifest[relative] = ("directory", None)
            elif path.is_file():
                digest = hashlib.sha256()
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise RuntimeError("Restore mismatch")
                    for block in iter(lambda: stream.read(65536), b""):
                        digest.update(block)
                manifest[relative] = ("file", digest.hexdigest())
            else:
                raise RuntimeError("Restore mismatch")
    return manifest


def restic(destination, key, cwd, *args):
    result = subprocess.run(
        ["restic", "--no-cache", "--json", "-r", destination.directory, *args],
        cwd=cwd, env={"PATH": os.environ["PATH"], "HOME": str(cwd.parent),
                      "RESTIC_PASSWORD": key},
        capture_output=True, check=True, timeout=120,
    )
    if args[0] not in ("backup", "snapshots"):
        return []
    return [json.loads(line) for line in result.stdout.splitlines()]


def exercise():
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
        dest.snapshot = snapshot
        dest.save()
        response = restic(dest, key, source, "snapshots", dest.snapshot)
        if not response or not response[0] or not response[0][0].get("id", "").startswith(dest.snapshot):
            raise RuntimeError("Snapshot mismatch")
        restic(dest, key, source, "check", "--read-data")
        target = root / "restore"
        target.mkdir()
        restic(dest, key, source, "restore", dest.snapshot, "--target", str(target))
        if tree_manifest(target) != expected_manifest:
            raise RuntimeError("Restore mismatch")
        dest.verified = True
        dest.save()
        return dest
