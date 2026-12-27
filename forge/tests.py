import platform
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from .drill import exercise, restic
from .models import Destination, Server


class RecoveryTests(TestCase):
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
