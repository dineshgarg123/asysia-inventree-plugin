"""Contract tests with stand-ins for host modules, not a Django integration test."""
from datetime import date
from importlib import import_module
from importlib.metadata import EntryPoint
from pathlib import Path
import re
import optional_plugin
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from asysia_inventory import InventoryPeriod
from asysia_inventory.inventree_adapter import AuthorizedSnapshot, PartSnapshot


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
                return response(status=405)
            return view.get(request, **params)
        return dispatch


def response(data=None, status=200, headers=None):
    return SimpleNamespace(data=data, status_code=status, headers=headers)


class StubUrlsMixin:
    def __init__(self):
        self.urlpatterns = self.URLS


class PluginFixture:
    def setUp(self):
        self.settings = SimpleNamespace()
        modules = {
            'asysia_inventree_plugin': optional_plugin,
            'django.conf': SimpleNamespace(settings=self.settings),
            'django.urls': SimpleNamespace(path=lambda route, view, name: (route, view, name)),
            'plugin': SimpleNamespace(InvenTreePlugin=type('Plugin', (), {})),
            'plugin.mixins': SimpleNamespace(UrlsMixin=StubUrlsMixin),
            'rest_framework.views': SimpleNamespace(APIView=StubView),
            'rest_framework.response': SimpleNamespace(Response=response),
        }
        with patch.dict(sys.modules, modules):
            config = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text()
            group = 'inventree_plugins'
            section = config.split(f'[project.entry-points.{group}]')[1].split('[')[0]
            name, value = re.findall(r'(\w+)\s*=\s*"([^"]+)"', section)[0]
            entry = EntryPoint(name=name, value=value, group=group)
            self.plugin_class = entry.load()
            self.module = import_module(entry.module)
        self.plugin = self.plugin_class()
        self.routes = {name: view for _, view, name in self.plugin.urlpatterns}
        self.request = SimpleNamespace(user=SimpleNamespace(is_authenticated=True, is_active=True), method='GET')
        self.day = date(2026, 12, 20)

    def provide(self, part=4, history=(2, 2), lead=2, horizon=()):
        snapshot = PartSnapshot(part, self.day, 3, history, horizon, lead)
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = Mock(
            return_value=AuthorizedSnapshot(self.request.user, frozenset({9}), snapshot))

    def call(self, endpoint='prediction'):
        return self.routes[endpoint](self.request, part_id=4)


class PluginTests(PluginFixture, unittest.TestCase):
    def test_registration(self):
        self.assertIs(self.plugin_class, self.module.AsysiaPlugin)
        config = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text()
        self.assertIn('asysia_inventree_plugin = "optional_plugin"', config)
        self.assertEqual(self.plugin.SLUG, 'asysia-inventory')
        self.assertEqual([(route, name) for route, _, name in self.plugin.urlpatterns],
                         [('parts/<int:part_id>/prediction/', 'prediction'),
                          ('parts/<int:part_id>/projection/', 'projection')])

    def test_host_permission_and_authentication_defaults(self):
        view = self.module.Prediction
        self.assertIs(view.permission_classes, StubView.permission_classes)
        self.assertIs(view.authentication_classes, StubView.authentication_classes)
        self.assertEqual(view.role_required, 'stock.view')

    def test_read_only(self):
        self.provide()
        self.assertEqual(self.module.Prediction.http_method_names, ['get'])
        for endpoint in self.routes:
            for method in ('PUT', 'POST', 'PATCH', 'DELETE'):
                self.request.method = method
                self.assertEqual(self.call(endpoint).status_code, 405)
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT.assert_not_called()

    def test_provider_required(self):
        self.assertEqual(self.call().status_code, 503)

    def test_denied_or_mismatched_part(self):
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = Mock(return_value=None)
        self.assertEqual(self.call().status_code, 404)
        self.provide(part=5)
        self.assertEqual(self.call().status_code, 404)

    def test_incomplete_or_invalid_inputs(self):
        for kwargs in (dict(history=()), dict(lead=None), dict(lead=-1),
                       dict(history=(2, 2), lead=16)):
            self.provide(**kwargs)
            self.assertEqual(self.call().status_code, 422)
        self.provide()
        self.assertEqual(self.call('projection').status_code, 422)

    def test_prediction(self):
        self.provide(history=(0,) * 28 + (15, 10))
        result = self.call()
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT.assert_called_once_with(self.request.user, 4)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['part_id'], 4)
        self.assertEqual(result.data['on_hand'], 3)
        self.assertEqual(result.data['historical_daily_demand'], [0] * 28 + [15, 10])
        self.assertEqual(result.data['lead_time_days'], 2)
        self.assertEqual(result.data['baseline_safety_stock'], 8)
        self.assertEqual(result.data['predictive_safety_stock'], 14)
        self.assertEqual(result.data['confidence'], 'low')
        self.assertTrue(result.data['assumptions'])
        self.assertEqual(result.headers['Cache-Control'], 'private, no-store')

    def test_insufficient_history_is_rejected(self):
        self.provide()
        result = self.call()
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.data['detail'], 'Insufficient demand history')
        self.assertEqual(result.data['history_days'], 2)
        self.assertNotIn('predictive_safety_stock', result.data)

    def test_projection_only(self):
        self.provide(history=(5,) * 7, horizon=(InventoryPeriod(self.day, 5),))
        self.assertEqual(self.call('projection').data, {
            'part_id': 4, 'as_of': self.day, 'on_hand': 3,
            'lead_time_days': 2, 'history_days': 7,
            'first_stockout_date': self.day,
            'projected_balance': ((self.day, -2.0),),
            'assumptions': (
                'Complete consecutive daily observations with a fixed lead time.',
                'Target is cycle service probability. Future demand resembles the observed period.',
                'Safety stock is rounded up to whole units. Overlapping windows are dependent.',
                'Projection uses supplied periods only, with receipts before demand.',
            ),
        })

    def test_synthetic_fixture_through_both_handlers(self):
        # Exercise the integration provider itself. Only the host and ORM are fakes.
        part = Mock(pk=4)
        part.get_stock_count.return_value = 8
        model = Mock()
        model.objects.filter.return_value.first.return_value = part
        modules = {
            'InvenTree.wsgi': SimpleNamespace(application=object()),
            'django.conf': SimpleNamespace(settings=self.settings),
            'django.utils.timezone': SimpleNamespace(localdate=lambda: self.day),
            'part.models': SimpleNamespace(Part=model),
        }
        with patch.dict(sys.modules, modules):
            from runpy import run_path
            run_path(str(Path(__file__).resolve().parents[1] / 'integration_test' / 'fixture_wsgi.py'))
        self.request.user = SimpleNamespace(is_authenticated=True, is_active=True, is_superuser=True,
                                            username='asysia_admin')
        expected = dict(part_id=4, as_of=self.day, on_hand=8.0, lead_time_days=2, history_days=7,
                        first_stockout_date=date(2026, 12, 22),
                        projected_balance=((date(2026, 12, 21), 3),
                                           (date(2026, 12, 22), -2),
                                           (date(2026, 12, 23), 13)),
                        assumptions=(
                            'Complete consecutive daily observations with a fixed lead time.',
                            'Target is cycle service probability. Future demand resembles the observed period.',
                            'Safety stock is rounded up to whole units. Overlapping windows are dependent.',
                            'Projection uses supplied periods only, with receipts before demand.',
                        ))
        projected = self.call('projection')
        self.assertEqual(projected.status_code, 200)
        self.assertEqual(projected.data, expected)
        prediction = self.call().data
        for key, value in expected.items():
            self.assertEqual(prediction[key], value)
        self.assertEqual(prediction['baseline_safety_stock'], 0)
        self.assertEqual(prediction['predictive_safety_stock'], 0)
        self.assertEqual(prediction['confidence'], 'low')
        part.get_stock_count.assert_called_with(include_variants=False)
        model.objects.filter.assert_called_with(pk=4, IPN='ASY-315-C')
        self.assertEqual(part.get_stock_count.call_count, 2)
        for flag in ('is_active', 'is_superuser', 'username'):
            with patch.object(self.request.user, flag, False):
                for endpoint in self.routes:
                    self.assertEqual(self.call(endpoint).status_code, 404)
        self.assertEqual(model.objects.filter.call_count, 2)

    def test_missing_and_invalid_values_both_routes(self):
        for endpoint in self.routes:
            for kwargs in (dict(history=()), dict(lead=None), dict(lead=True),
                           dict(history=(None,)), dict(history=(False,)),
                           dict(history=(-2,)), dict(horizon=(InventoryPeriod(self.day, 0, -1),))):
                with self.subTest(route=endpoint, kwargs=kwargs):
                    self.provide(**{'horizon': (InventoryPeriod(self.day, 1),), **kwargs})
                    self.assertEqual(self.call(endpoint).status_code, 422)

    def test_variable_demand_and_shortfall(self):
        # Population sigma=5. ceil(1.65 * 5 * sqrt(2)) = 12.
        self.provide(history=(0, 10) * 15, horizon=(InventoryPeriod(self.day, 5),))
        data = self.call().data
        self.assertEqual(data['baseline_safety_stock'], 12)
        self.assertEqual(data['predictive_safety_stock'], 0)
        self.assertEqual(data['first_stockout_date'], self.day)

    def test_delayed_receipt(self):
        from datetime import timedelta
        days = [self.day + timedelta(days=i) for i in range(4)]
        for arrival, balances in [(2, [-2, -7, 8, 3]), (3, [-2, -7, -12, 3])]:
            self.provide(history=(5,) * 30, horizon=tuple(
                InventoryPeriod(day, 5, 20 if i == arrival else 0)
                for i, day in enumerate(days)))
            for endpoint in self.routes:
                data = self.call(endpoint).data
                self.assertEqual(data['projected_balance'], tuple(zip(days, balances)))
                self.assertEqual(data['first_stockout_date'], days[0])

    def test_zero_demand(self):
        self.provide(history=(0,) * 30, horizon=(InventoryPeriod(self.day, 0),))
        data = self.call().data
        self.assertEqual(data['projected_balance'], ((self.day, 3),))
        self.assertIsNone(data['first_stockout_date'])
        self.assertEqual(data['predictive_safety_stock'], 0)
