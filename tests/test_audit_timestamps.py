"""Offline audit time checks. The example dates are synthetic."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from asysia_inventory.history import HistoryUnavailable, _instant
from asysia_inventory.inventree_adapter import InvenTreeError
from integration_test import demand_fixture as fixture


class AuditTimeTests(TestCase):
    def test_utc_designators(self):
        expected = datetime(2026, 1, 1, 0, 0, 1, 123456, tzinfo=timezone.utc)
        for suffix in ('Z', '+00:00'):
            self.assertEqual(_instant('2026-01-01T00:00:01.123456' + suffix), expected)

    def test_positive_offset_previous_day(self):
        self.assertEqual(_instant('2026-01-01T00:15:00+05:30'),
                         datetime(2025, 12, 31, 18, 45, tzinfo=timezone.utc))

    def test_negative_offset_next_day(self):
        self.assertEqual(_instant('2025-12-31T23:59:59-07:00'),
                         datetime(2026, 1, 1, 6, 59, 59, tzinfo=timezone.utc))

    def test_naive_remains_untrusted(self):
        for value in ('2026-01-01 00:01', '2026-01-01T00:01:14', '2025-11-02 01:30'):
            with self.subTest(value=value), self.assertRaises(HistoryUnavailable):
                _instant(value)

    def test_invalid_times(self):
        for value in (None, '', 'not-a-date', '2026-02-30T00:00Z',
                      '2026-01-01T24:00:00Z', '2026-01-01T00:00:00+25:00'):
            with self.subTest(value=value), self.assertRaises(HistoryUnavailable):
                _instant(value)

    @staticmethod
    def row(pk=14):
        return dict(pk=pk, model_type='stock.stockitem', object_pk='23',
                    parent_model_type='part.part', parent_object_pk='7',
                    timestamp='2025-11-02 01:30', event_type=60)

    @patch('builtins.print')
    def test_repeated_local_minute_uses_exact_record(self, output):
        # The same displayed minute occurs twice during the New York fall-back.
        instants = {14: datetime(2025, 11, 2, 5, 30, 42, 456789, tzinfo=timezone.utc),
                    15: datetime(2025, 11, 2, 6, 30, 3, 5, tzinfo=timezone.utc)}
        lookup = Mock(side_effect=lambda pk, item, part: instants[pk])
        zone = ZoneInfo('America/New_York')
        page = dict(count=2, next=None, results=[self.row(14), self.row(15)])
        result = fixture.precise_audit_page(
            page, 7, lookup, lambda dt: dt.astimezone(zone).strftime('%Y-%m-%d %H:%M'), set())
        self.assertEqual([_instant(row['timestamp']) for row in result['results']],
                         list(instants.values()))
        lookup.assert_any_call(14, '23', 7)
        self.assertEqual(page['results'][0]['timestamp'], '2025-11-02 01:30')
        self.assertIn('pk=14', output.call_args_list[0].args[0])
        self.assertEqual(result['count'], 2)

    def test_reject_naive_storage_and_render_mismatch(self):
        for stamp in (datetime(2025, 11, 2, 1, 30),
                      datetime(2025, 11, 2, 1, 31, tzinfo=timezone.utc)):
            with self.subTest(stamp=stamp), self.assertRaisesRegex(RuntimeError, 'pk=14'):
                fixture.precise_audit_page(
                    {'results': [self.row()]}, 7, Mock(return_value=stamp),
                    lambda dt: dt.strftime('%Y-%m-%d %H:%M'), set())

    def test_missing_and_invalid_ids_fail_before_timestamp_lookup(self):
        lookup = Mock()
        missing = self.row()
        del missing['pk']
        for row, reason in ((missing, 'Missing'), (self.row(True), 'Invalid'),
                            (self.row('14'), 'Invalid'), (self.row(0), 'Invalid')):
            with self.subTest(row=row), self.assertRaisesRegex(InvenTreeError, reason):
                fixture.precise_audit_page({'results': [row]}, 7, lookup, Mock(), set())
        lookup.assert_not_called()

    def test_wrong_parent_blocked_before_lookup(self):
        lookup = Mock()
        with self.assertRaises(RuntimeError):
            fixture.precise_audit_page({'results': [self.row()]}, 8, lookup, Mock(), set())
        lookup.assert_not_called()

    def test_fixture_identifiers(self):
        self.assertEqual((fixture.IPN, fixture.SO, fixture.PO),
                         ('ASY-336-C', 'SO-0336', 'PO-0336'))
