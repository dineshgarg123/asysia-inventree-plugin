"""Beta regression coverage for read-only InvenTree integration.

Offline only: no network, database, Docker, or host InvenTree runtime.
"""
from datetime import date, timedelta
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from asysia_inventory import InventoryPeriod, calculate_baseline
from asysia_inventory.history import HistoricalDemandSource, HistoryScope, HistoryUnavailable
from asysia_inventory.inventree_adapter import (
    AuthenticationError,
    InvenTreeError,
    InvenTreeRESTSource,
    PartSnapshot,
)
from asysia_inventory.predictive import EmpiricalSafetyStockEngine


def _response(data, status=200):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    resp = BytesIO(body)
    resp.status = status
    resp.__enter__ = lambda s: s
    resp.__exit__ = Mock(return_value=False)
    return resp


class PermissionRegressionTests(unittest.TestCase):
    def test_adapter_401_403_are_authentication_errors(self):
        source = InvenTreeRESTSource('https://inventory.example', 'secret')
        for code in (401, 403):
            with self.subTest(code=code):
                err = HTTPError('https://inventory.example/api/part/4/', code, 'denied', {}, None)
                with patch.object(source._client, 'open', side_effect=err):
                    with self.assertRaises(AuthenticationError) as caught:
                        source.get_part_snapshot(4)
                self.assertIs(type(caught.exception), AuthenticationError)
                self.assertNotIn('secret', str(caught.exception))

    def test_history_denial_happens_before_any_network_call(self):
        client = InvenTreeRESTSource('https://inventory.example', 'secret')
        client._client.open = Mock()
        for grant in (None, HistoryScope(PartSnapshot(8, date(2025, 4, 1), 1, (), (), 1),
                                         date(2024, 1, 1), frozenset({1}))):
            source = HistoricalDemandSource(client, lambda _pid, g=grant: g)
            with self.subTest(grant=grant), self.assertRaises(PermissionError):
                source.get_part_snapshot(7)
        client._client.open.assert_not_called()

    def test_plugin_denies_when_provider_missing_or_rejects(self):
        # Contract-level: provider is the authorization boundary.
        from tests.test_plugin import PluginTests

        case = PluginTests('test_provider_required')
        case.setUp()
        try:
            case.test_provider_required()
            case.test_denied_or_mismatched_part()
        finally:
            case.doCleanups()


class MissingHistoryRegressionTests(unittest.TestCase):
    def test_baseline_rejects_missing_demand_history(self):
        with self.assertRaises(ValueError):
            calculate_baseline(on_hand=8, historical_daily_demand=[], horizon=(), lead_time_days=2)

    def test_predictive_rejects_missing_demand_history(self):
        engine = EmpiricalSafetyStockEngine()
        snap = PartSnapshot(7, date(2025, 4, 1), 8, (), (), 2)
        with self.assertRaises(ValueError):
            engine.predict(snap)

    def test_history_source_rejects_window_without_observations(self):
        client = InvenTreeRESTSource('https://inventory.example', 'dummy')
        client._client.open = Mock(return_value=_response({'results': [], 'next': None, 'count': 0}))
        scope = HistoryScope(PartSnapshot(7, date(2025, 4, 1), 8, (), (), 2),
                             date(2024, 1, 1), frozenset({9}))
        source = HistoricalDemandSource(client, lambda _pid: scope, days=30)
        with self.assertRaises(HistoryUnavailable):
            source.get_part_snapshot(7)


class InvalidLeadTimeRegressionTests(unittest.TestCase):
    def test_baseline_rejects_invalid_lead_times(self):
        for lead in (0, -1, 2.5, True, None, '2'):
            with self.subTest(lead=lead), self.assertRaises(ValueError):
                calculate_baseline(on_hand=1, historical_daily_demand=[1, 2], horizon=(),
                                   lead_time_days=lead)

    def test_predictive_rejects_invalid_lead_times(self):
        engine = EmpiricalSafetyStockEngine()
        for lead in (0, -1, 2.5, True, None):
            snap = PartSnapshot(7, date(2025, 4, 1), 8, (1,) * 30, (), lead)
            with self.subTest(lead=lead), self.assertRaises(ValueError):
                engine.predict(snap)


class IncorrectStockQuantityRegressionTests(unittest.TestCase):
    def test_adapter_rejects_invalid_on_hand_values(self):
        source = InvenTreeRESTSource('https://inventory.example', 'secret')
        for value in (None, True, -1, 'NaN', 'inf', '-inf', 'bad', [], {}):
            with self.subTest(value=value):
                with patch.object(source._client, 'open', return_value=_response({'pk': 4, 'in_stock': value})):
                    with self.assertRaises(InvenTreeError):
                        source.get_part_snapshot(4)

    def test_baseline_rejects_invalid_quantities(self):
        day = date(2026, 12, 21)
        bad = (None, True, -1, float('inf'), float('nan'), '1')
        for value in bad:
            with self.subTest(on_hand=value), self.assertRaises(ValueError):
                calculate_baseline(on_hand=value, historical_daily_demand=[1], horizon=(), lead_time_days=1)
            with self.subTest(demand=value), self.assertRaises(ValueError):
                calculate_baseline(on_hand=1, historical_daily_demand=[value], horizon=(), lead_time_days=1)
            with self.subTest(receipt=value), self.assertRaises(ValueError):
                calculate_baseline(on_hand=1, historical_daily_demand=[1],
                                   horizon=[InventoryPeriod(day, 0, value)], lead_time_days=1)


class RateLimitRegressionTests(unittest.TestCase):
    @patch('asysia_inventory.inventree_adapter.time.sleep')
    def test_adapter_429_is_reported_without_leaking_token(self, sleep):
        source = InvenTreeRESTSource('https://inventory.example', 'secret')
        err = HTTPError('https://inventory.example/api/part/4/', 429, 'secret-body', {}, None)
        with patch.object(source._client, 'open', side_effect=err):
            with self.assertRaises(InvenTreeError) as caught:
                source.get_part_snapshot(4)
        self.assertEqual([call.args for call in sleep.call_args_list], [(1,), (2,)])
        self.assertNotIsInstance(caught.exception, AuthenticationError)
        self.assertNotIn('secret', str(caught.exception))

    def test_fixture_read_policy_retries_429_then_succeeds(self):
        # Uses existing fixture throttling policy (GET-only).
        from integration_test.demand_fixture import FixtureReads

        dispatch = Mock()
        ok = Mock(status_code=200)
        ok.get.return_value = None
        limited = Mock(status_code=429)
        limited.get.return_value = '1'
        dispatch.side_effect = [limited, ok]
        reads = FixtureReads(dispatch)
        with patch('integration_test.demand_fixture.time.sleep') as sleep:
            result = reads.get('/api/part/4/', object())
        self.assertIs(result, ok)
        sleep.assert_called_once_with(1)
        self.assertEqual([c.args[0] for c in dispatch.call_args_list], ['/api/part/4/'] * 2)


class DeterministicCalculationRegressionTests(unittest.TestCase):
    def test_readme_conventional_fixture(self):
        t0 = date(2026, 12, 21)
        horizon = [InventoryPeriod(t0 + timedelta(days=i), 5, 20 if i == 2 else 0) for i in range(3)]
        result = calculate_baseline(on_hand=8, historical_daily_demand=[5] * 7,
                                   horizon=horizon, lead_time_days=2)
        self.assertEqual(result.average_daily_demand, 5)
        self.assertEqual(result.conventional_safety_stock, 0)
        self.assertEqual(result.reorder_point, 10)
        self.assertEqual(result.suggested_order_qty, 2)
        self.assertEqual(result.first_stockout_date, date(2026, 12, 22))
        self.assertEqual(result.projected_balance, ((date(2026, 12, 21), 3.0),
                                                    (date(2026, 12, 22), -2.0),
                                                    (date(2026, 12, 23), 13.0)))

    def test_predictive_empirical_fixture(self):
        # From README: 28 zeros followed by 15 and 10 units, 2-day lead, 95%.
        snap = PartSnapshot(7, date(2025, 4, 1), 8, (0,) * 28 + (15, 10), (), 2)
        result = EmpiricalSafetyStockEngine().predict(snap, service_level=0.95)
        self.assertEqual(result.window_count, 29)
        self.assertEqual(result.lead_time_quantile, 15)
        self.assertEqual(result.predictive_safety_stock, 14)
        self.assertEqual(result.baseline_safety_stock, 8)
        self.assertEqual(result.confidence, 'low')
        self.assertTrue(result.indicators)


class ReadOnlyApiRegressionTests(unittest.TestCase):
    def test_rest_adapter_uses_get_with_no_body(self):
        source = InvenTreeRESTSource('https://inventory.example', 'secret')
        calls = []

        def fake_open(request, timeout=None):
            calls.append((request.get_method(), request.data, request.full_url, timeout))
            if request.full_url.split('?', 1)[0].endswith('/part/'):
                payload = [{'pk': 4, 'in_stock': 2}]
            else:
                payload = {'pk': 4, 'in_stock': 2}
            return _response(payload)

        with patch.object(source._client, 'open', side_effect=fake_open):
            detail = source.get_part_snapshot(4)
            rows = list(source.iter_part_snapshots())
        self.assertEqual(detail.part_id, 4)
        self.assertEqual([r.part_id for r in rows], [4])
        self.assertTrue(calls)
        for method, body, url, timeout in calls:
            self.assertEqual(method, 'GET')
            self.assertIsNone(body)
            self.assertIn('/api/part/', url)
            self.assertEqual(timeout, 10)

    def test_plugin_routes_reject_mutating_methods(self):
        from tests.test_plugin import PluginTests

        case = PluginTests('test_read_only')
        case.setUp()
        try:
            case.test_read_only()
        finally:
            case.doCleanups()


if __name__ == '__main__':
    unittest.main()
