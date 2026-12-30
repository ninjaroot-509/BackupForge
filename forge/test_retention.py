from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase, TestCase

from .retention import Snapshot, preview_latest, preview_restic_inventory
from .drill import restic
from .models import Destination, Server


class RetentionPreviewTests(SimpleTestCase):
    def test_rejects_invalid_restic_inventory(self):
        valid = {"id": "a" * 64, "hostname": "host", "time": "2026-01-01T12:00:00Z"}
        bad_entries = [None, {}, {**valid, "id": "bad"}, {**valid, "hostname": ""},
                       {**valid, "time": "broken"}, {**valid, "time": "2026-01-01T12:00:00"}]
        for payload in ("bad json", "{}", *(json.dumps([entry]) for entry in bad_entries),
                        json.dumps([valid, valid])):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                preview_restic_inventory(payload, 1)

    def test_rejects_invalid_timezone_offset_components(self):
        entry = {"id": "a" * 64, "hostname": "host"}
        for offset in ("+01:60", "-12:99", "+24:00"):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                preview_restic_inventory(json.dumps([{**entry, "time": "2026-01-01T12:00:00" + offset}]), 1)

    def test_accepts_valid_timezone_offset_components(self):
        entry = {"id": "a" * 64, "hostname": "host", "time": "2026-01-01T12:00:00+01:59"}
        self.assertEqual(len(preview_restic_inventory(json.dumps([entry]), 1).retained), 1)

    def test_nanosecond_order_does_not_fall_back_to_id(self):
        entries = [{"id": "a" * 64, "hostname": "host", "time": "2026-01-01T00:00:00.123456001Z"},
                   {"id": "b" * 64, "hostname": "host", "time": "2026-01-01T01:00:00.123456999+01:00"}]
        result = preview_restic_inventory(json.dumps(entries), 1)
        self.assertEqual(result.retained[0].id, "b" * 64)

    def test_groups_compare_instants_and_break_ties_by_id(self):
        utc = timezone.utc
        inventory = [
            Snapshot("older", "a", datetime(2026, 1, 1, 12, tzinfo=utc)),
            Snapshot("b", "a", datetime(2026, 1, 1, 9, tzinfo=timezone(timedelta(hours=-4)))),
            Snapshot("a", "a", datetime(2026, 1, 1, 13, tzinfo=utc)),
            Snapshot("other", "b", datetime(2020, 1, 1, tzinfo=utc)),
        ]
        result = preview_latest(inventory, 1)
        self.assertEqual([s.id for s in result.retained], ["a", "other"])
        self.assertEqual([s.id for s in result.outside_limit], ["b", "older"])
        self.assertEqual(len(inventory), 4)

    def test_empty_zero_and_large_limits(self):
        item = Snapshot("one", "group", datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(preview_latest([], 1).retained, ())
        self.assertEqual(preview_latest([item], 0).outside_limit, (item,))
        self.assertEqual(preview_latest([item], 5).retained, (item,))

    def test_rejects_invalid_limits_and_inventory(self):
        item = Snapshot("one", "group", datetime(2026, 1, 1, tzinfo=timezone.utc))
        for value in (-1, True, 1.5, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                preview_latest([item], value)
        for inventory in ([item, item], [Snapshot("", "g", item.time)],
                          [Snapshot("id", "", item.time)],
                          [Snapshot("id", "g", datetime(2026, 1, 1))], [object()]):
            with self.subTest(inventory=inventory), self.assertRaises(ValueError):
                preview_latest(inventory, 1)


class ResticInventoryPreviewTests(TestCase):
    def test_real_disposable_inventory_is_read_only_and_restorable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            fixture = source / "fixture"
            host = Server.objects.create(hostname="synthetic", system="test")
            dest = Destination.objects.create(server=host, directory=str(root / "repo"))
            key = "synthetic-test-key"
            restic(dest, key, source, "init")
            ids = []
            for date, contents in (("2020-01-01 12:00:00", b"first"),
                                   ("2021-01-01 12:00:00", b"second")):
                fixture.write_bytes(contents)
                events = restic(dest, key, source, "backup", "--host", "synthetic", "--time", date, "fixture")
                ids.append(next(event["snapshot_id"] for event in events if event.get("snapshot_id")))
            before = restic(dest, key, source, "snapshots")[0]
            preview = preview_restic_inventory(json.dumps(before), 1)
            self.assertTrue(preview.retained[0].id.startswith(ids[1]))
            self.assertTrue(preview.outside_limit[0].id.startswith(ids[0]))
            self.assertEqual(restic(dest, key, source, "snapshots")[0], before)
            restic(dest, key, source, "check", "--read-data")
            target = root / "restore"
            target.mkdir()
            restic(dest, key, source, "restore", ids[1], "--target", str(target))
            self.assertEqual((target / "fixture").read_bytes(), b"second")
