from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from .retention import Snapshot, preview_latest


class RetentionPreviewTests(SimpleTestCase):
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
