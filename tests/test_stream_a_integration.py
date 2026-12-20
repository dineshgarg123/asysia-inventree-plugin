"""Offline Stream A integration from audited demand through the plugin API."""
from datetime import date, timedelta
from importlib import import_module
from importlib.metadata import EntryPoint
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from integration_test.demand_fixture import FixtureReads, fixture_client
from integration_test.history_provider import authorized_snapshot_provider
from asysia_inventory.history import HistoryScope
from asysia_inventory.inventree_adapter import PartSnapshot

END = date(2025, 4, 1)
ADMIN = SimpleNamespace(is_authenticated=True, is_active=True)


class StubView:
    permission_classes = object()
    authentication_classes = object()

    @classmethod
    def as_view(cls, **kwargs):
        def dispatch(request, **params):
            view = cls()
            for key, value in kwargs.items():
                setattr(view, key, value)
            if request.method.lower() not in view.http_method_names:
                return reply(status=405)
            return view.get(request, **params)
        return dispatch


def reply(data=None, status=200, headers=None):
    return SimpleNamespace(data=data, status_code=status, headers=headers)


def drf_reply(status, retry_after=None, data=None):
    result = SimpleNamespace(status_code=status, data=data)

    def get(key, default=None):
        return retry_after if key == 'Retry-After' else default

    result.get = get
    return result


def audit_event(pk, item, quantity, day):
    return dict(
        pk=pk, model_type='stock.stockitem', object_pk=str(item),
        parent_model_type='part.part', parent_object_pk='4', action=1,
        timestamp=f'{day}T12:00:00Z', event_type=60,
        changes={'location': [9, None]},
        deltas={'quantity': quantity, 'salesorder': {'pk': 1}},
    )


def allocation(pk, item, quantity, day):
    return dict(
        pk=pk, part=4, item=item, quantity=quantity, order=1, shipment=pk,
        shipment_detail=dict(pk=pk, order=1, shipment_date=day),
    )


def page(rows, following=None):
    return dict(results=rows, next=following, count=2)


class StreamAIntegrationTests(TestCase):
    def setUp(self):
        self.settings = SimpleNamespace()
        modules = {
            'asysia_inventree_plugin': import_module('optional_plugin'),
            'django.conf': SimpleNamespace(settings=self.settings),
            'django.urls': SimpleNamespace(path=lambda route, view, name: (route, view, name)),
            'plugin': SimpleNamespace(InvenTreePlugin=type('Plugin', (), {})),
            'plugin.mixins': SimpleNamespace(UrlsMixin=type(
                'UrlsMixin', (), {'__init__': lambda self: setattr(self, 'urlpatterns', self.URLS)})),
            'rest_framework.views': SimpleNamespace(APIView=StubView),
            'rest_framework.response': SimpleNamespace(Response=reply),
        }
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        config = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text()
        section = config.split('[project.entry-points.inventree_plugins]')[1].split('[')[0]
        name, value = re.findall(r'(\w+)\s*=\s*"([^"]+)"', section)[0]
        entry = EntryPoint(name=name, value=value, group='inventree_plugins')
        module = import_module(entry.module)
        plugin = module.AsysiaPlugin()
        self.routes = {name: view for _, view, name in plugin.urlpatterns}
        self.request = SimpleNamespace(user=ADMIN, method='GET')
        self.events = [
            audit_event(1, 11, 15, '2025-03-30'),
            audit_event(2, 12, 10, '2025-03-31'),
        ]
        self.allocations = [
            allocation(1, 11, 15, '2025-03-30'),
            allocation(2, 12, 10, '2025-03-31'),
        ]

    def call(self, endpoint='prediction'):
        return self.routes[endpoint](self.request, part_id=4)

    def scope(self, lead=2, locations=frozenset({9})):
        snapshot = PartSnapshot(4, END, 8, (), (), lead)
        return HistoryScope(snapshot, END - timedelta(days=31), locations)

    def paged_client(self, *, throttle=True):
        calls = {'/api/audit/': 0, '/api/order/so-allocation/': 0}
        throttled = [False]

        def dispatch(path, user):
            self.assertIs(user, ADMIN)
            route = urlsplit(path)
            endpoint = route.path
            self.assertIn(endpoint, calls)
            calls[endpoint] += 1
            if throttle and endpoint == '/api/audit/' and not throttled[0]:
                throttled[0] = True
                return drf_reply(429, '1')
            offset = int(parse_qs(route.query).get('offset', ['0'])[0])
            if endpoint == '/api/audit/':
                first = page([self.events[0]], '?' + route.query.replace('offset=0', 'offset=1'))
                second = page([self.events[1]])
                data = first if offset == 0 else second
            else:
                data = page(self.allocations)
            return drf_reply(200, data=data)

        reads = FixtureReads(dispatch)
        return fixture_client(reads, ADMIN, lambda value: value), calls

    def direct_client(self, events=None, allocations=None):
        client = Mock()
        client._iter_part_audit.return_value = self.events if events is None else events
        client._iter_sales_allocations.return_value = (
            self.allocations if allocations is None else allocations)
        return client

    def install(self, *, grant, client):
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = authorized_snapshot_provider(
            grant=grant, client=lambda user: client, days=30)

    def test_audited_history_drives_comparison_with_bounded_retry_and_pagination(self):
        client, calls = self.paged_client()
        self.install(grant=lambda user, pk: self.scope() if user is ADMIN and pk == 4 else None,
                     client=client)
        with patch('integration_test.demand_fixture.time.sleep') as sleep, \
                patch('builtins.print'):
            result = self.call()
        sleep.assert_called_once_with(1)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['on_hand'], 8)
        self.assertEqual(result.data['historical_daily_demand'], [0] * 28 + [15, 10])
        self.assertEqual(result.data['lead_time_days'], 2)
        self.assertEqual(result.data['baseline_safety_stock'], 8)
        self.assertEqual(result.data['predictive_safety_stock'], 14)
        self.assertEqual(result.data['confidence'], 'low')
        self.assertTrue(result.data['assumptions'])
        self.assertEqual(calls, {'/api/audit/': 3, '/api/order/so-allocation/': 1})
        self.assertEqual(result.headers['Cache-Control'], 'private, no-store')

        self.request.method = 'POST'
        self.assertEqual(self.call().status_code, 405)
        self.assertEqual(calls, {'/api/audit/': 3, '/api/order/so-allocation/': 1})

    def test_read_client_bound_only_after_valid_grant(self):
        calls = []
        client = self.direct_client()

        def factory(user):
            calls.append(user)
            return client

        with self.assertRaises(ValueError):
            authorized_snapshot_provider(grant=lambda user, pk: self.scope(), client=client)
        for locations, status in ((frozenset(), 404), (frozenset({9}), 200)):
            self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = authorized_snapshot_provider(
                grant=lambda user, pk: self.scope(locations=locations), client=factory)
            self.assertEqual(self.call().status_code, status)
        self.assertEqual(calls, [ADMIN])

    def test_denied_user_does_not_read_audit(self):
        client = self.direct_client()
        self.install(grant=lambda user, pk: None, client=client)
        self.assertEqual(self.call().status_code, 404)
        client._iter_part_audit.assert_not_called()

    def test_unknown_lead_time_is_rejected_before_reads(self):
        client = self.direct_client()
        self.install(grant=lambda user, pk: self.scope(lead=None), client=client)
        result = self.call()
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.data['detail'], 'Invalid planning inputs')
        client._iter_part_audit.assert_not_called()

    def test_insufficient_history_is_rejected(self):
        self.install(grant=lambda user, pk: self.scope(lead=16),
                     client=self.direct_client())
        result = self.call()
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.data['detail'], 'Insufficient demand history')
        self.assertEqual(result.data['history_days'], 30)
        self.assertNotIn('predictive_safety_stock', result.data)

    def test_location_grant_filters_demand(self):
        self.install(grant=lambda user, pk: self.scope(locations=frozenset({10})),
                     client=self.direct_client())
        result = self.call()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['historical_daily_demand'], [0] * 30)
        self.assertEqual(result.data['predictive_safety_stock'], 0)
