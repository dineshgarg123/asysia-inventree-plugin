"""Offline Gunicorn provider through the real history, pagination and plugin code."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from functools import wraps
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

from asysia_inventory.inventree_adapter import AuthorizedSnapshot
from integration_test import demand_fixture as fixture
from tests.test_plugin import PluginFixture
from tests.test_stream_a_integration import END, allocation, audit_event, drf_reply


class HistoricalWSGITests(PluginFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.request.user
        self.user.username = 'asysia_admin'
        self.user.is_superuser = True
        self.part = Mock(pk=4, IPN=fixture.IPN, creation_date=END)
        self.part.name = fixture.MARK
        self.parts = Mock()
        self.parts.objects.filter.side_effect = self.lookup_part
        self.locations = {fixture.MAIN: 9, fixture.SECOND: 10}
        stock = Mock()
        stock.objects.get.side_effect = lambda name: SimpleNamespace(pk=self.locations[name])
        self.balances = {9: 100, 10: 20}
        self.part.stock_entries.side_effect = self.stock_entries
        self.cursor = Mock()
        self.cursor.fetchone.return_value = ('asysia_test', 'asysia_test')
        self.connection = Mock(vendor='postgresql', in_atomic_block=False,
                               settings_dict=dict(HOST='db', PORT='5432', NAME='asysia_test',
                                                  USER='asysia_test'))
        self.connection.cursor.side_effect = lambda: nullcontext(self.cursor)
        self.connection.get_autocommit.return_value = True
        self.events = [audit_event(1, 21, 15, '2025-04-01'),
                       audit_event(2, 22, 10, '2025-04-01')]
        self.allocations = [allocation(1, 21, 15, '2025-03-30'),
                            allocation(2, 22, 10, '2025-03-31')]
        self.audit = Mock()
        self.audit.objects.values_list.return_value.get.return_value = datetime(
            2025, 4, 1, 12, tzinfo=timezone.utc)
        serializer = Mock()
        serializer.return_value.fields = {
            'timestamp': SimpleNamespace(to_representation=lambda dt: dt.strftime('%Y-%m-%dT%H:%M:%SZ'))}
        self.factory = Mock()
        self.factory.get.side_effect = lambda path, **kwargs: SimpleNamespace(path=path)
        self.dispatches = []
        self.orderings = []
        self.page_size = 100
        self.reverse_serialized = None
        case = self

        class FixtureList:
            @classmethod
            def as_view(cls, **kwargs):
                case.assertEqual(kwargs, {'scope': 'fixture'})
                return lambda request: case.dispatch(request, cls())

            def paginate_queryset(self, queryset):
                return queryset.rows

        self.view = FixtureList.as_view(scope='fixture')
        self.view.cls = FixtureList
        self.view.initkwargs = {'scope': 'fixture'}
        modules = {
            'InvenTree.wsgi': SimpleNamespace(application=object()),
            'django.conf': SimpleNamespace(settings=self.settings),
            'django.utils.timezone': SimpleNamespace(localdate=lambda: self.day),
            'django.db': SimpleNamespace(connection=self.connection,
                                         transaction=SimpleNamespace(atomic=nullcontext)),
            'part.models': SimpleNamespace(Part=self.parts),
            'stock.models': SimpleNamespace(StockLocation=stock),
            'audit.models': SimpleNamespace(AuditLogEntry=self.audit),
            'audit.serializers': SimpleNamespace(AuditLogEntrySerializer=serializer),
            'django.urls': SimpleNamespace(resolve=lambda path: SimpleNamespace(
                func=self.view, args=(), kwargs={})),
            'rest_framework.test': SimpleNamespace(
                APIRequestFactory=lambda: self.factory,
                force_authenticate=lambda request, user: setattr(request, 'user', user)),
        }
        directory = Path(__file__).resolve().parents[1] / 'integration_test'
        for context in (patch.dict(sys.modules, modules),
                        patch.object(sys, 'path', [str(directory), *sys.path]),
                        patch.dict(os.environ, ASYSIA_FIXTURE_PROJECT=fixture.PROJECT,
                                   ASYSIA_336_VERIFIED_LEAD_DAYS='2')):
            context.start()
            self.addCleanup(context.stop)
        os.environ.pop('ASYSIA_336_TEST_LEAD_DAYS', None)
        os.environ.pop('COMPOSE_PROJECT_NAME', None)
        runpy.run_path(str(directory / 'fixture_wsgi.py'))
        self.provider = self.settings.ASYSIA_AUTHORIZED_SNAPSHOT

    def lookup_part(self, **filters):
        match = all(getattr(self.part, key) == value for key, value in filters.items())
        return SimpleNamespace(first=lambda: self.part if match else None)

    def stock_entries(self, *, location, include_variants, in_stock):
        self.assertFalse(include_variants)
        self.assertTrue(in_stock)
        return [SimpleNamespace(location_id=location.pk, part_id=4,
                                quantity=self.balances[location.pk])]

    def dispatch(self, request, view):
        self.assertIs(request.user, self.user)
        url = urlsplit(request.path)
        self.dispatches.append(url.path)
        query = parse_qs(url.query)
        if url.path == '/api/audit/':
            self.assertEqual(query['model_id'], ['4'])
            self.assertEqual(query['min_date'], ['2025-02-28'])
            rows = self.events
        else:
            self.assertEqual(url.path, '/api/order/so-allocation/')
            self.assertEqual(query['part'], ['4'])
            rows = self.allocations
        # Emulate a host filter backend that ignores ordering=pk and keeps its
        # default order. Only an explicit queryset order changes the page cut.
        def order_by(field):
            self.orderings.append((url.path, field))
            return SimpleNamespace(rows=sorted(rows, key=lambda row: row[field]))

        ordered = view.paginate_queryset(SimpleNamespace(rows=rows, order_by=order_by))
        start = int(query['offset'][0])
        end = start + self.page_size
        page = ordered[start:end]
        if self.reverse_serialized is rows:
            page = list(reversed(page))
        following = None
        if end < len(ordered):
            following = '?' + url.query.replace(f'offset={start}', f'offset={end}')
        return drf_reply(200, data=dict(results=page, count=len(ordered), next=following))

    def test_scoped_verified_history_and_read_only_projection(self):
        grant = self.provider(self.user, 4)
        self.assertIsInstance(grant, AuthorizedSnapshot)
        self.assertIs(grant.user, self.user)
        self.assertEqual(grant.locations, frozenset({9, 10}))
        self.assertEqual(grant.snapshot.as_of, END)
        self.assertEqual(grant.snapshot.historical_daily_demand, (0,) * 28 + (15, 10))
        self.assertEqual(self.cursor.execute.call_args_list, [
            call('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'),
            call('SELECT current_database(), current_user')])
        self.part.get_stock_count.assert_not_called()
        for period in grant.snapshot.scheduled_horizon:
            self.assertEqual(period.scheduled_receipts, 0)
            self.assertAlmostEqual(period.demand, 25 / 30)
        for route in self.routes:
            result = self.call(route)
            self.assertEqual(result.status_code, 200)
            data = result.data
            self.assertEqual((data['on_hand'], data['history_days'], data['lead_time_days']),
                             (120, 30, 2))
            self.assertEqual(data['projected_balance'], (
                (END + timedelta(days=1), 119.166667), (END + timedelta(days=2), 118.333333)))
            self.assertIsNone(data['first_stockout_date'])
            if route == 'prediction':
                self.assertEqual(sum(data['historical_daily_demand']), 25)
                self.assertEqual((data['baseline_safety_stock'], data['predictive_safety_stock']),
                                 (8, 14))
        self.assertEqual(self.dispatches, ['/api/audit/', '/api/order/so-allocation/'] * 3)

    def test_denial_and_wrong_methods_precede_reads(self):
        for flag in ('is_authenticated', 'is_active', 'is_superuser', 'username'):
            with patch.object(self.user, flag, False):
                self.assertIsNone(self.provider(self.user, 4))
        for method in ('POST', 'PATCH', 'PUT', 'DELETE'):
            self.request.method = method
            for route in self.routes:
                self.assertEqual(self.call(route).status_code, 405)
        self.parts.objects.filter.assert_not_called()
        self.assertIsNone(self.provider(self.user, 8))
        self.part.name = 'collision'
        self.request.method = 'GET'
        self.assertEqual(self.call().status_code, 404)
        self.part.stock_entries.assert_not_called()
        self.factory.get.assert_not_called()

    def test_verified_lead_required_and_controls_horizon(self):
        for value in (None, '', '0', '-1', '1.5', '16', 'true'):
            if value is None:
                del os.environ['ASYSIA_336_VERIFIED_LEAD_DAYS']
            else:
                os.environ['ASYSIA_336_VERIFIED_LEAD_DAYS'] = value
            self.assertEqual(self.call().status_code, 422)
        self.factory.get.assert_not_called()
        os.environ['ASYSIA_336_VERIFIED_LEAD_DAYS'] = '15'
        self.assertEqual(len(self.call('projection').data['projected_balance']), 15)

    def enable_synthetic(self):
        del os.environ['ASYSIA_336_VERIFIED_LEAD_DAYS']
        os.environ['ASYSIA_336_TEST_LEAD_DAYS'] = '2'
        os.environ['COMPOSE_PROJECT_NAME'] = fixture.PROJECT

    def test_synthetic_label_on_both_routes_only_in_test_mode(self):
        verified = {route: self.call(route).data for route in self.routes}
        self.enable_synthetic()
        for route in self.routes:
            result = self.call(route)
            self.assertEqual(result.status_code, 200)
            label, *rest = result.data['assumptions']
            self.assertIn('Synthetic supplier lead time of 2 days', label)
            self.assertIn('does not represent observed supplier performance', label)
            self.assertEqual(dict(result.data, assumptions=tuple(rest)), verified[route])
            self.assertFalse(any('synthetic' in line.lower() for line in verified[route]['assumptions']))
        self.events.clear()
        self.assertEqual(self.call().status_code, 422)

    def test_synthetic_mode_requires_explicit_isolated_project(self):
        self.enable_synthetic()
        for project in (None, '', 'other', fixture.PROJECT + ' '):
            with patch.dict(os.environ):
                if project is None:
                    del os.environ['ASYSIA_FIXTURE_PROJECT']
                else:
                    os.environ['ASYSIA_FIXTURE_PROJECT'] = project
                for route in self.routes:
                    self.assertEqual(self.call(route).status_code, 404)
        os.environ['COMPOSE_PROJECT_NAME'] = 'other'
        self.assertEqual(self.call().status_code, 404)
        self.cursor.execute.assert_not_called()
        self.part.stock_entries.assert_not_called()
        self.factory.get.assert_not_called()

    def test_synthetic_lead_is_exactly_two_and_excludes_verified_setting(self):
        for value in ('2', '', 'invalid'):
            with patch.dict(os.environ, ASYSIA_336_TEST_LEAD_DAYS=value):
                self.assertEqual(self.call().status_code, 422)
        self.enable_synthetic()
        with patch.dict(os.environ, ASYSIA_336_VERIFIED_LEAD_DAYS=''):
            self.assertEqual(self.call().status_code, 422)
        for value in ('', '0', '-2', '1', '3', '02', '2 ', '2.0', 'true'):
            os.environ['ASYSIA_336_TEST_LEAD_DAYS'] = value
            self.assertEqual(self.call().status_code, 422)
        self.part.stock_entries.assert_not_called()
        self.factory.get.assert_not_called()

    def test_invalid_isolation_or_location_fails_closed(self):
        with patch.dict(os.environ, ASYSIA_FIXTURE_PROJECT='other'):
            self.assertEqual(self.call().status_code, 404)
        with patch.object(self.connection, 'in_atomic_block', True):
            self.assertEqual(self.call().status_code, 404)
        self.cursor.execute.assert_not_called()
        self.cursor.fetchone.return_value = ('other', 'asysia_test')
        with self.assertLogs(self.module.__name__, 'ERROR') as logs:
            self.assertEqual(self.call().status_code, 503)
        self.assertIn('unexpected snapshot provider failure', logs.output[0])
        self.assertNotIn('Wrong database or project', logs.output[0])
        self.cursor.fetchone.return_value = ('asysia_test', 'asysia_test')
        self.locations[fixture.SECOND] = 9
        self.assertEqual(self.call().status_code, 404)
        self.locations[fixture.SECOND] = 10
        self.balances[10] = 19
        self.assertEqual(self.call().status_code, 422)
        self.factory.get.assert_not_called()

    def test_default_descending_query_is_ordered_before_each_page_cut(self):
        self.enable_synthetic()
        self.page_size = 1
        self.events.reverse()
        self.allocations.reverse()
        result = self.call()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['historical_daily_demand'], [0] * 28 + [15, 10])
        self.assertEqual(sum(result.data['historical_daily_demand']), 25)
        self.assertEqual(self.orderings, [('/api/audit/', 'pk')] * 2
                         + [('/api/order/so-allocation/', 'pk')] * 2)
        lookups = self.audit.objects.values_list.return_value.get.call_args_list
        self.assertEqual([c.kwargs['pk'] for c in lookups], [1, 2])

    def test_extra_url_permission_wrapper_cannot_be_dropped(self):
        @wraps(self.view)
        def restricted(request):
            return drf_reply(403)

        self.view = restricted
        with self.assertLogs(self.module.__name__, 'ERROR') as logs:
            self.assertEqual(self.call().status_code, 503)
        self.assertIn('unexpected snapshot provider failure', logs.output[0])
        self.assertNotIn('Unexpected fixture route wrapper', logs.output[0])
        self.assertEqual(self.dispatches, [])

    def test_duplicate_audit_pk_across_pages_still_fails(self):
        self.page_size = 1
        self.events[1]['pk'] = self.events[0]['pk']
        with self.assertLogs(self.module.__name__, 'ERROR') as logs:
            self.assertEqual(self.call().status_code, 503)
        self.assertIn('inventory source read failed', logs.output[0])
        self.assertEqual(self.dispatches, ['/api/audit/'] * 2)

    def test_unordered_source_logs_safely_and_retains_pagination_checks(self):
        self.enable_synthetic()
        for rows, stage in ((self.events, '_iter_part_audit'),
                            (self.allocations, '_completed_allocations')):
            with self.subTest(stage=stage):
                self.reverse_serialized = rows
                with self.assertLogs(self.module.__name__, 'ERROR') as logs:
                    response = self.call()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.data, {'detail': 'Inventory source unavailable'})
                self.assertEqual(len(logs.records), 1)
                self.assertIsNone(logs.records[0].exc_info)
                self.assertIn('inventory source read failed', logs.output[0])
                self.assertNotIn('Traceback', logs.output[0])
                self.assertNotIn('_completed_allocations', logs.output[0])

    def test_unexpected_failures_log_once_without_exposing_backend_details(self):
        for operation in (self.cursor.execute, self.part.stock_entries, self.factory.get,
                          self.audit.objects.values_list.return_value.get):
            with self.subTest(operation=operation), patch.object(
                    operation, 'side_effect', RuntimeError('private backend detail')):
                with self.assertLogs(self.module.__name__, 'ERROR') as logs:
                    response = self.call()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.data, {'detail': 'Snapshot provider unavailable'})
                self.assertEqual(len(logs.records), 1)
                self.assertIsNone(logs.records[0].exc_info)
                self.assertNotIn('Traceback', logs.output[0])
                self.assertNotIn(self.user.username, logs.output[0])
                self.assertNotIn('private backend detail', logs.output[0])

    def test_source_drift_never_substitutes_expected_history(self):
        self.events[0]['changes']['location'] = [999, None]
        self.assertEqual(self.call().status_code, 422)
        self.events[0]['changes']['location'] = [9, None]
        self.events[0]['deltas']['quantity'] = self.allocations[0]['quantity'] = 14
        self.assertEqual(self.call('projection').status_code, 422)
        self.events.clear()
        self.assertEqual(self.call().status_code, 422)
