import platform
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from .drill import exercise, restic
from .models import Destination, Server


class RecoveryTests(TestCase):
    def test_successive_snapshots_restore_their_original_contents(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            host = Server.objects.create(hostname="incremental-fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-incremental-key"
            restic(dest, key, source, "init")
            fixture = source / "fixture"
            fixture.write_bytes(b"first version")
            first_events = restic(dest, key, source, "backup", "fixture")
            first = next(e["snapshot_id"] for e in first_events if e.get("snapshot_id"))
            fixture.write_bytes(b"second version")
            second_events = restic(dest, key, source, "backup", "fixture")
            second = next(e["snapshot_id"] for e in second_events if e.get("snapshot_id"))
            self.assertNotEqual(first, second)
            restic(dest, key, source, "check", "--read-data")
            for snapshot, expected in ((first, b"first version"), (second, b"second version")):
                target = root / snapshot
                target.mkdir()
                restic(dest, key, source, "restore", snapshot, "--target", str(target))
                self.assertEqual((target / "fixture").read_bytes(), expected)

    def test_round_trip(self):
        dest = exercise()
        dest.refresh_from_db()
        self.assertTrue(dest.verified)
        self.assertEqual(dest.server.system, platform.system())
        self.assertRegex(dest.snapshot, r"^[0-9a-f]{64}$")
        self.assertFalse(Path(dest.directory).exists())

    def test_wrong_key(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            host = Server.objects.create(hostname="fixture", system="Linux")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            restic(dest, "synthetic-test-only", root, "init")
            with self.assertRaises(subprocess.CalledProcessError) as error:
                restic(dest, "invalid-test-key", root, "snapshots")
            self.assertNotIn("invalid-test-key", str(error.exception))
            self.assertFalse(dest.verified)
