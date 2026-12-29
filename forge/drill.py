"""Disposable recovery exercise. No external paths or network targets."""
import json
import os
import platform
import secrets
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .models import Destination, Server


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
        events = restic(dest, key, source, "backup", "fixture")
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
        restored = target / "fixture"
        if (set(target.iterdir()) != {restored} or restored.is_symlink()
                or not restored.is_file() or restored.read_bytes() != expected):
            raise RuntimeError("Restore mismatch")
        dest.verified = True
        dest.save()
        return dest
