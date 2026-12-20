"""Contract tests for the 1.7.7 audit API and scoped daily history."""
from dataclasses import replace
from datetime import date, timedelta
from io import BytesIO
import json
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from asysia_inventory import InventoryPeriod, calculate_baseline
from asysia_inventory.history import HistoricalDemandSource, HistoryScope, HistoryUnavailable
from asysia_inventory.inventree_adapter import (
    AuthenticationError, InvenTreeError, InvenTreeRESTSource, PartSnapshot,
)

END = date(2025, 4, 1)
SNAP = PartSnapshot(7, END, 8, (), (InventoryPeriod(END, 2),), 2)
SCOPE = HistoryScope(SNAP, END - timedelta(days=180), frozenset({9}))
AUDIT = 'https://test.example/site/api/audit/'
AUDIT_NEXT = ('?limit=100&model_type=part.part&model_id=7&include_children=true'
              '&min_date=2024-12-30&max_date=2025-04-02&ordering=pk&offset=')
ALLOC_NEXT = ('?limit=100&part=7&include_variants=false&assigned_to_shipment=true'
              '&shipment_detail=true&ordering=pk&offset=1')


def event(pk, code=60, qty='2.5', item=None, when='2025-03-31T12:00:00Z', location=9):
    return dict(pk=pk, model_type='stock.stockitem', object_pk=str(item or pk),
                parent_model_type='part.part', parent_object_pk='7', action=1,
                timestamp=when, event_type=code, changes={'location': [location, None]},
                deltas={'quantity': qty, 'salesorder': {'pk': pk}, 'customer': {'pk': 1}, 'buildorder': {'pk': 2}})


def allocation(pk, qty='2.5', item=None, day='2025-03-31'):
    return dict(pk=pk, part=7, item=item or pk, quantity=qty, order=pk, shipment=pk+100,
                shipment_detail={'pk': pk+100, 'order': pk, 'shipment_date': day})


def page(rows, following=None, count=None):
    return dict(results=rows, next=following, count=len(rows) if count is None else count)


def reply(data):
    response = BytesIO(json.dumps(data).encode())
    response.status = 200
    return response


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.client = InvenTreeRESTSource('https://test.example/site', 'dummy', timeout=4)
        self.client._client.open = self.open = Mock()
        self.grant = Mock(return_value=SCOPE)
        self.client._iter_sales_allocations = Mock(return_value=[])

    def source(self, **options):
        return HistoricalDemandSource(self.client, self.grant, **options)

    def series(self, *rows, **options):
        self.open.side_effect = [reply(page(rows))]
        return self.source(**options).get_part_snapshot(7).historical_daily_demand

    def test_scoped_snapshot_and_default_window(self):
        self.client._iter_sales_allocations.return_value = [allocation(1)]
        self.open.return_value = reply(page([event(1)]))
        result = self.source().get_part_snapshot(7)
        self.assertEqual(result, replace(SNAP, historical_daily_demand=(0,) * 89 + (2.5,)))
        self.assertEqual(SNAP.historical_daily_demand, ())
        self.grant.assert_called_once_with(7)
        self.assertEqual(calculate_baseline(
            on_hand=result.on_hand, historical_daily_demand=result.historical_daily_demand,
            horizon=result.scheduled_horizon, lead_time_days=result.lead_time_days,
        ).projected_balance, ((END, 6),))

    def test_shipment_categories_and_fractional_totals(self):
        self.client._iter_sales_allocations.return_value = [allocation(1, '0.1')]
        direct = event(2, 100, '0.2')
        del direct['deltas']['customer']
        direct['changes']['customer'] = [None, '4']
        self.assertEqual(self.series(event(1, qty='0.1'), direct, event(3, 57))[-1], 0.3)

    def test_manufacturing_only(self):
        self.client._iter_sales_allocations.return_value = [allocation(1)]
        manual = event(5, 30)
        del manual['deltas']['buildorder']
        rows = [event(1), event(2, 57, 4), event(3, 30, 2), event(4, 35), manual]
        self.assertEqual(self.series(*rows, mode='manufacturing')[-1], 6)
        self.assertEqual(self.series(*rows)[-1], 2.5)

    def test_transfers_receipts_adjustments_returns_and_related_rows(self):
        for code in (1, 5, 6, 10, 11, 12, 13, 15, 20, 25, 31, 35, 36, 40, 42,
                     45, 46, 47, 48, 50, 55, 56, 70, 80, 105, None):
            with self.subTest(code=code):
                self.assertEqual(self.series(event(1, code, 1000)), (0,) * 90)

    def test_bulk_split_creation_and_parent_balance(self):
        self.client._iter_sales_allocations.return_value = [allocation(2, 3)]
        split = event(2)
        split.update(action=0, changes={'quantity': [None, '3']}, deltas={'salesorder': {'pk': 2}})
        self.grant.return_value = replace(SCOPE, locations=None)
        self.assertEqual(self.series(event(1, 42, 97), split)[-1], 3)
        split['action'] = 1
        with self.assertRaises(HistoryUnavailable):
            self.series(split)

    def test_duplicate_identity_reversal_and_reshipment(self):
        self.client._iter_sales_allocations.return_value = [
            allocation(1, item=11), allocation(3, item=11)]
        first = event(1, item=11)
        returned = event(2, 105, item=11)
        again = event(3, item=11)
        # The history layer also handles non-REST sources with duplicate events.
        self.client._iter_part_audit = Mock(return_value=[again, returned, first, first])
        self.assertEqual(self.source().get_part_snapshot(7).historical_daily_demand[-1], 5)
        del self.client._iter_part_audit
        self.grant.return_value = replace(SCOPE, voided_events=frozenset({1}))
        self.assertEqual(self.series(first, returned, again)[-1], 2.5)

    def test_void_return_does_not_authorize_another_dispatch(self):
        for code in (15, 31, 80, 105):
            self.grant.return_value = replace(SCOPE, voided_events=frozenset({2}))
            with self.subTest(code=code), self.assertRaisesRegex(HistoryUnavailable, 'Repeated'):
                self.series(event(1, 100), event(2, code, item=1), event(3, 100, item=1))

    def test_conflicts_and_unresolved_repeated_outbound(self):
        self.client._iter_sales_allocations.return_value = [allocation(1)]
        for row in (event(1, qty=4), event(2, 100, item=1)):
            with self.assertRaises(HistoryUnavailable):
                self.client._iter_part_audit = Mock(return_value=[event(1), row])
                self.source().get_part_snapshot(7)

    def test_window_boundaries_and_zero_days(self):
        for days in (30, 90, 180):
            start = END - timedelta(days=days)
            rows = [event(i, qty=1, when=f'{day}T00:00:00Z')
                    for i, day in enumerate((start - timedelta(days=1), start,
                                             END - timedelta(days=1), END), 1)]
            self.client._iter_sales_allocations.return_value = [
                allocation(i, 1, day=row['timestamp'][:10]) for i, row in enumerate(rows, 1)]
            self.assertEqual(self.series(*rows, days=days), (1,) + (0,) * (days-2) + (1,))

    def test_dst_and_local_midnight(self):
        rows = [event(i, qty=1, when=t) for i, t in enumerate((
            '2025-03-09T04:59:59Z', '2025-03-09T05:00:00Z',
            '2025-03-10T03:59:59+00:00', '2025-03-10T04:00:00Z'), 1)]
        self.client._iter_sales_allocations.return_value = [
            allocation(i, 1, day=f'2025-03-{day:02}') for i, day in enumerate((8, 9, 9, 10), 1)]
        values = self.series(*rows, zone='America/New_York', days=30)
        self.assertEqual(values[6:9], (1, 2, 1))

    def test_invalid_times_and_unclassified_rows(self):
        self.client._iter_sales_allocations.return_value = [allocation(1)]
        for change in (dict(timestamp=None), dict(timestamp='bad'),
                       dict(timestamp='2025-03-31T01:00:00'), dict(event_type=0),
                       dict(event_type=999), dict(event_type=False),
                       dict(object_pk=None), dict(deltas=None), dict(event_type=100, deltas={'quantity': 1})):
            with self.subTest(change=change), self.assertRaises(HistoryUnavailable):
                self.series(dict(event(1), **change))

    def test_bad_amounts_never_become_zero(self):
        self.client._iter_sales_allocations.return_value = [allocation(1)]
        for amount in (True, None, 'NaN', 'Infinity', '-1', 0, 'bad', [], '1e9999'):
            with self.subTest(amount=amount), self.assertRaises(HistoryUnavailable):
                self.series(event(1, qty=amount))

    def test_missing_coverage_and_no_observations(self):
        for rows in ([], [event(1, when='2025-04-01T00:00:00Z')],
                     [dict(pk=1, model_type='part.part', object_pk='7')]):
            with self.assertRaises(HistoryUnavailable):
                self.series(*rows)
        self.open.reset_mock()
        self.grant.return_value = replace(SCOPE, complete_from=END - timedelta(days=89))
        with self.assertRaises(HistoryUnavailable):
            self.series(event(1))
        self.open.assert_not_called()

    def test_denial_precedes_network(self):
        for grant in (None, replace(SCOPE, snapshot=replace(SNAP, part_id=8)),
                      replace(SCOPE, locations=frozenset()),
                      replace(SCOPE, locations=frozenset({True}))):
            self.grant.return_value = grant
            with self.assertRaises(PermissionError):
                self.source().get_part_snapshot(7)
        self.open.assert_not_called()

    def test_location_and_parent_linkage(self):
        self.client._iter_sales_allocations.return_value = [allocation(1), allocation(2)]
        self.assertEqual(self.series(event(1), event(2, location=19))[-1], 2.5)
        for change in (dict(parent_object_pk='8'), dict(parent_model_type=None),
                       dict(changes={}), dict(changes={'location': [None, 9]})):
            with self.assertRaises(HistoryUnavailable):
                self.series(dict(event(1), **change))

    def test_authenticated_pagination_and_related_objects(self):
        self.client._iter_sales_allocations.return_value = [allocation(1), allocation(2)]
        other = dict(event(5), model_type='part.bomitem')
        self.open.side_effect = [reply(page([event(1), event(2)], AUDIT_NEXT + '2', 3)),
                                 reply(page([other], count=3))]
        self.assertEqual(self.source().get_part_snapshot(7).historical_daily_demand[-1], 5)
        for call, offset in zip(self.open.call_args_list, ('0', '2')):
            request = call.args[0]
            self.assertEqual(request.get_method(), 'GET')
            self.assertEqual(request.get_header('Authorization'), 'Token dummy')
            self.assertEqual(call.kwargs, {'timeout': 4})
            self.assertEqual(request.full_url.split('?')[0], AUDIT)
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params['offset'], [offset])
            self.assertEqual(params['model_type'], ['part.part'])
            self.assertEqual(params['model_id'], ['7'])
            self.assertEqual(params['include_children'], ['true'])
            self.assertEqual(params['min_date'], ['2024-12-30'])
            self.assertEqual(params['max_date'], ['2025-04-02'])

    def test_failed_or_changed_page_discards_partial_data(self):
        for last in (reply(page([event(2)], count=3)),
                     HTTPError(AUDIT, 403, 'denied', {}, None)):
            self.open.side_effect = [reply(page([event(1)], AUDIT_NEXT + '1', 2)), last]
            with self.assertRaises(AuthenticationError if isinstance(last, HTTPError) else InvenTreeError):
                self.source().get_part_snapshot(7)

    def test_calendar_underflow_fails_before_reads(self):
        self.grant.return_value = replace(SCOPE, snapshot=replace(SNAP, as_of=date.min))
        with self.assertRaises(HistoryUnavailable):
            self.source().get_part_snapshot(7)
        self.open.assert_not_called()

    def test_changed_audit_filter_fails_before_second_read(self):
        link = AUDIT_NEXT.replace('model_id=7', 'model_id=8') + '1'
        self.open.return_value = reply(page([event(1)], link, 2))
        with self.assertRaises(InvenTreeError):
            self.source().get_part_snapshot(7)
        self.open.assert_called_once()

    def test_bad_or_unsafe_pages(self):
        for data in ([], page([dict(event(1), pk=None)]), {'results': [], 'next': None}, page([event(1)], count=3),
                     page([event(1)], 'https://other.example/?offset=1', 2),
                     page([event(1)], '?offset=0', 2)):
            self.open.side_effect = [reply(data)]
            with self.assertRaises(InvenTreeError):
                self.source().get_part_snapshot(7)

    def test_invalid_options(self):
        for kwargs in (dict(days=60), dict(days=30.0), dict(mode='both')):
            with self.assertRaises(ValueError):
                self.source(**kwargs)
        with self.assertRaises(ValueError):
            self.source().get_part_snapshot(True)
        self.open.assert_not_called()

    def test_overlapping_pages_cannot_displace_unseen_records(self):
        self.open.side_effect = [reply(page([event(1)], AUDIT_NEXT + '1', 2)),
                                 reply(page([event(1)], count=2))]
        with self.assertRaisesRegex(InvenTreeError, 'duplicate'):
            self.source().get_part_snapshot(7)

    def test_untyped_customer_change_cannot_establish_zero_demand(self):
        row = dict(event(1, None), changes={'customer': [None, 42]})
        with self.assertRaises(HistoryUnavailable):
            self.series(row)

    def test_scope_and_calendar_validation(self):
        for scope in (replace(SCOPE, snapshot=replace(SNAP, as_of=date.max)),
                      replace(SCOPE, voided_events=frozenset({-1})),
                      replace(SCOPE, complete_from=None)):
            self.grant.return_value = scope
            with self.assertRaises(HistoryUnavailable):
                self.source().get_part_snapshot(7)
        self.open.assert_not_called()

    def test_redacted_customer_or_build_reference(self):
        for code, field, mode in [(100, 'customer', 'shipment'), (30, 'buildorder', 'manufacturing')]:
            row = event(1, code)
            row['deltas'][field] = {'pk': None}
            with self.assertRaises(HistoryUnavailable):
                self.series(row, mode=mode)

    def test_manufacturing_void_and_reinstall(self):
        self.grant.return_value = replace(SCOPE, voided_events=frozenset({1}))
        self.assertEqual(self.series(event(1, 30, 2, item=3), event(2, 31, item=3),
                                     event(3, 30, 1, item=3), mode='manufacturing')[-1], 1)


class CompletedShipmentTests(unittest.TestCase):
    """Exercise both real paginated GET paths with offline HTTP responses."""

    def setUp(self):
        self.client = InvenTreeRESTSource('https://test.example/site', 'dummy')
        self.client._client.open = self.open = Mock()
        self.source = HistoricalDemandSource(self.client, lambda _: SCOPE, days=30)

    def series(self, events, allocations):
        self.open.side_effect = [reply(page(events)), reply(page(allocations))]
        return self.source.get_part_snapshot(7).historical_daily_demand

    def test_observed_stock_creation_has_no_demand(self):
        creation = dict(event(1, 1), action=0, deltas=None, changes={
            'id': [None, 1], 'part': [None, 7], 'quantity': [None, '8.00000'],
            'location': [None, 9], 'creation_date': [None, '2025-03-31']})
        self.assertEqual(self.series([creation], []), (0,) * 30)

    def test_purchase_receipt_internal_transfer_and_consuming_transfer(self):
        receipt = dict(event(1, 70), action=0, deltas={'purchaseorder': {'pk': 4}},
                       changes={'quantity': [None, '20'], 'location': [None, 9]})
        move = dict(event(2, 20), changes={'location': [9, 10]})
        removal = dict(event(3, 12), deltas={'removed': 5, 'quantity': 15},
                       changes={'quantity': ['20', '15']})
        for row in (receipt, move, removal):
            with self.subTest(code=row['event_type']):
                self.assertEqual(self.series([row], []), (0,) * 30)

    def test_shipment_business_date_and_allocation_api(self):
        rows = [event(1, when='2025-04-01T04:30:00Z'), event(2, 20)]
        result = self.series(rows, [allocation(1, day='2025-03-29')])
        self.assertEqual(result, (0,) * 27 + (2.5, 0, 0))
        request = self.open.call_args.args[0]
        self.assertEqual(request.get_method(), 'GET')
        self.assertEqual(request.get_header('Authorization'), 'Token dummy')
        url = urlsplit(request.full_url)
        self.assertEqual(url.path, '/site/api/order/so-allocation/')
        query = parse_qs(url.query)
        self.assertEqual(query['shipment_detail'], ['true'])
        self.assertEqual(query['part'], ['7'])
        self.assertEqual(query['include_variants'], ['false'])

    def test_unshipped_allocations_do_not_imply_consumption(self):
        pending = [allocation(1, day=None), dict(allocation(2), shipment=None,
                                                 shipment_detail=None)]
        self.assertEqual(self.series([event(3, 1)], pending), (0,) * 30)
        with self.assertRaises(HistoryUnavailable):
            self.series([event(1)], pending)

    def test_require_both_sides_of_shipment(self):
        for events, allocations in (([event(1)], []), ([event(1, 1)], [allocation(1)]),
                                    ([event(1, 70)], [allocation(1)]),
                                    ([event(1, 20)], [allocation(1)])):
            with self.subTest(events=events), self.assertRaises(HistoryUnavailable):
                self.series(events, allocations)

    def test_mismatched_and_ambiguous_allocations(self):
        for change in (dict(part=8), dict(item=88), dict(quantity=3), dict(order=5),
                       dict(shipment=4), dict(shipment_detail=None),
                       dict(shipment_detail={'pk': 101, 'order': 1})):
            with self.subTest(change=change), self.assertRaises(HistoryUnavailable):
                self.series([event(1)], [dict(allocation(1), **change)])
        with self.assertRaises(HistoryUnavailable):
            self.series([event(1)], [allocation(1), dict(allocation(1), pk=2)])

    def test_paginated_allocations_count_each_shipment_once(self):
        self.open.side_effect = [reply(page([event(1), event(2)])),
                                 reply(page([allocation(1)], ALLOC_NEXT, 2)),
                                 reply(page([allocation(2)], count=2))]
        result = self.source.get_part_snapshot(7)
        self.assertEqual(result.historical_daily_demand, (0,) * 29 + (5,))

    def test_missing_order_deletion_or_transfer_shape_fails_closed(self):
        for change in (dict(deltas={'quantity': 2.5}), dict(action=2),
                       dict(changes={'location': [9, 10]})):
            with self.subTest(change=change), self.assertRaises(HistoryUnavailable):
                self.series([dict(event(1), **change)], [allocation(1)])

    def test_build_reference_required_without_sales_access(self):
        source = HistoricalDemandSource(self.client, lambda _: SCOPE, mode='manufacturing')
        for change in (dict(deltas={'quantity': 2.5}),
                       dict(changes={'location': [9, None], 'consumed_by': [None, 12]})):
            self.open.side_effect = [reply(page([dict(event(1, 57), **change)]))]
            with self.assertRaises(HistoryUnavailable):
                source.get_part_snapshot(7)
        self.assertEqual(self.open.call_count, 2)

    def test_direct_customer_and_dst_still_use_local_dispatch_time(self):
        source = HistoricalDemandSource(self.client, lambda _: SCOPE, days=30,
                                        zone='America/New_York')
        rows = [event(1, 100, when='2025-03-10T03:59:59Z'),
                event(2, 100, when='2025-03-10T04:00:00Z')]
        self.open.side_effect = [reply(page(rows)), reply(page([]))]
        self.assertEqual(source.get_part_snapshot(7).historical_daily_demand[7:9], (2.5, 2.5))
