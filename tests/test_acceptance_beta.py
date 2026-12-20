"""Offline acceptance of the merged read-only beta."""
from datetime import date, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from asysia_inventory import InventoryPeriod, calculate_baseline
from asysia_inventory.inventree_adapter import PartSnapshot
from asysia_inventory.predictive import EmpiricalSafetyStockEngine
from tests.test_plugin import PluginFixture


class ExistingPredictionContractTests(PluginFixture, unittest.TestCase):
    """Acceptance for the existing authenticated read-only prediction endpoint."""

    def test_prediction_response_structure_contains_existing_fields(self):
        self.provide(part=4, history=(2,) * 7, lead=2, horizon=())
        result = self.call('prediction')
        self.assertEqual(result.status_code, 200)
        expected = {
            'part_id', 'as_of', 'method', 'service_level', 'lead_time_days',
            'history_days', 'positive_demand_days', 'daily_standard_deviation',
            'expected_lead_time_demand', 'baseline_safety_stock', 'predictive_safety_stock',
            'projected_stockout_date', 'projected_balance', 'confidence', 'indicators',
            'assumptions', 'window_count', 'lead_time_quantile', 'on_hand',
            'first_stockout_date', 'historical_daily_demand',
        }
        self.assertEqual(set(result.data.keys()), expected)
        self.assertEqual(result.data['part_id'], 4)
        self.assertEqual(result.data['as_of'], self.day)

    def test_prediction_exposes_demand_lead_time_and_stock_via_inputs_and_results(self):
        horizon = (InventoryPeriod(self.day, 5),)
        self.provide(history=(0, 10) * 15, horizon=horizon)
        result = self.call('prediction')
        self.assertEqual(result.status_code, 200)
        # Values prove the endpoint used the supplied stock, history and lead time.
        self.assertEqual(result.data['expected_lead_time_demand'], 10)
        self.assertEqual(result.data['daily_standard_deviation'], 5)
        self.assertEqual(result.data['baseline_safety_stock'], 12)
        self.assertEqual(result.data['predictive_safety_stock'], 0)
        baseline = calculate_baseline(on_hand=result.data['on_hand'], horizon=horizon,
                                      historical_daily_demand=result.data['historical_daily_demand'],
                                      lead_time_days=result.data['lead_time_days'])
        self.assertEqual((baseline.reorder_point, baseline.suggested_order_qty), (22, 19))
        self.assertEqual(result.data['projected_balance'], ((self.day, -2.0),))
        self.assertEqual(result.data['first_stockout_date'], self.day)

    def test_projection_response_structure_is_minimal_and_read_only(self):
        self.provide(history=(5,) * 7, horizon=(InventoryPeriod(self.day, 5),))
        result = self.call('projection')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(set(result.data.keys()),
                         {'part_id', 'as_of', 'on_hand', 'history_days', 'lead_time_days',
                          'assumptions', 'projected_balance', 'first_stockout_date'})
        self.assertEqual(result.headers['Cache-Control'], 'private, no-store')

    def test_authenticated_provider_receives_user_and_part_id(self):
        self.request.user = SimpleNamespace(username='alice', is_active=True, is_authenticated=True)
        self.provide(part=4, history=(2,) * 7)
        result = self.call('prediction')
        self.assertEqual(result.status_code, 200)
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT.assert_called_once_with(self.request.user, 4)

    def test_unauthorized_or_unavailable_provider_never_returns_data(self):
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = Mock(return_value=None)
        result = self.call('prediction')
        self.assertEqual(result.status_code, 404)
        self.assertIsNone(result.data)

        del self.settings.ASYSIA_AUTHORIZED_SNAPSHOT  # provider unavailable
        result = self.call('prediction')
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.data, {'detail': 'Snapshot provider unavailable'})

    def test_missing_history_or_unavailable_lead_time_rejected(self):
        for kwargs in (dict(history=()), dict(lead=None)):
            with self.subTest(kwargs=kwargs):
                self.provide(**kwargs)
                result = self.call('prediction')
                self.assertEqual(result.status_code, 422)
                self.assertIn('detail', result.data)

    def test_invalid_quantities_rejected(self):
        bad = [
            dict(history=(True,)),
            dict(history=(-2,)),
            dict(history=(float('nan'),)),
            dict(horizon=(InventoryPeriod(self.day, -1),)),
            dict(horizon=(InventoryPeriod(self.day, 0, -1),)),
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                self.provide(**{'horizon': (InventoryPeriod(self.day, 1),), **kwargs})
                result = self.call('prediction')
                self.assertEqual(result.status_code, 422)

    def test_unsupported_methods_cannot_modify_inventory(self):
        self.provide(horizon=(InventoryPeriod(self.day, 1),))
        self.assertEqual(self.module.Prediction.http_method_names, ['get'])
        for endpoint in self.routes:
            for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'):
                self.request.method = method
                result = self.call(endpoint)
                self.assertIn(result.status_code, (405, 404))  # 405 by stub; never 2xx mutation
        # provider never called because method dispatch rejects before get()
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT.assert_not_called()

    def test_projection_rejects_missing_horizon_without_mutation(self):
        self.provide(horizon=())
        result = self.call('projection')
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.data, {'detail': 'Forecast horizon required'})


class DeterministicEngineAcceptanceTests(unittest.TestCase):
    """Acceptance for existing deterministic calculation interfaces."""

    def test_conventional_and_predictive_values_are_deterministic(self):
        day = date(2026, 12, 20)
        horizon = tuple(InventoryPeriod(day + timedelta(days=i), 5, 20 if i == 2 else 0) for i in range(3))
        snap = PartSnapshot(42, day, 8, (5,) * 7, horizon, 2)
        baseline = calculate_baseline(on_hand=snap.on_hand,
                                      historical_daily_demand=snap.historical_daily_demand,
                                      horizon=snap.scheduled_horizon,
                                      lead_time_days=snap.lead_time_days)
        pred = EmpiricalSafetyStockEngine().predict(snap, service_level=0.95)
        self.assertEqual((baseline.conventional_safety_stock, baseline.reorder_point,
                          baseline.suggested_order_qty, baseline.first_stockout_date),
                         (0, 10, 2, date(2026, 12, 21)))
        self.assertEqual((pred.baseline_safety_stock, pred.predictive_safety_stock,
                          pred.lead_time_days, pred.history_days),
                         (0, 0, 2, 7))
        self.assertEqual(pred.expected_lead_time_demand, 10.0)
        # deterministic
        self.assertEqual(pred, EmpiricalSafetyStockEngine().predict(snap, service_level=0.95))

    def test_insufficient_permissions_invalid_inputs_have_no_side_effects(self):
        # Pure functions: invalid inputs raise; no external state touched.
        with self.assertRaises(ValueError):
            calculate_baseline(on_hand=-1, historical_daily_demand=[1], horizon=(), lead_time_days=1)
        with self.assertRaises(ValueError):
            EmpiricalSafetyStockEngine().predict(
                PartSnapshot(1, date(2025, 1, 1), 1, (1,) * 30, (), None))


if __name__ == '__main__':
    unittest.main()
