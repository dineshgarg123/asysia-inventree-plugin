"""Offline regression tests for the rolling-origin backtesting framework."""
from dataclasses import replace
from datetime import date, datetime, timedelta
from statistics import NormalDist
from unittest import TestCase

from asysia_inventory import calculate_baseline
from asysia_inventory.backtest import (
    DATASET_KINDS, ASSUMPTIONS, run_backtest, synthetic_dataset,
)
from asysia_inventory.inventree_adapter import PartSnapshot
from asysia_inventory.predictive import EmpiricalSafetyStockEngine

START = date(2025, 1, 1)
SPIKES = ((0.0,) * 19 + (40.0,)) * 2


class RangeTests(TestCase):
    def test_large_finite_rms(self):
        result = run_backtest(demand=(0,) * 7 + (1e200,), start=START,
                              lead_time_days=1, history_days=7)
        self.assertEqual(result.summary.baseline_root_mean_square_error, 1e200)
        self.assertEqual(result.summary.predictive_root_mean_square_error, 1e200)

    def test_dataset_dates_must_fit(self):
        with self.assertRaises(ValueError):
            synthetic_dataset('steady', days=2, start=date.max)


class RecordingEngine:
    def __init__(self):
        self.calls = []

    def predict(self, snapshot: PartSnapshot, *, service_level=0.95):
        self.calls.append((snapshot, service_level))
        return EmpiricalSafetyStockEngine().predict(snapshot, service_level=service_level)


class MismatchedEngine:
    def predict(self, snapshot: PartSnapshot, *, service_level=0.95):
        result = EmpiricalSafetyStockEngine().predict(snapshot, service_level=service_level)
        return replace(result, part_id=99)


class BacktestTests(TestCase):
    def run_spikes(self, **changes):
        options = dict(demand=SPIKES, start=START, lead_time_days=2,
                       history_days=20, service_level=0.95)
        options.update(changes)
        return run_backtest(**options)

    def test_no_future_demand_reaches_engine(self):
        engine = RecordingEngine()
        result = self.run_spikes(engine=engine)
        self.assertEqual(len(engine.calls), result.summary.total_origins)
        for period, (snapshot, level) in zip(result.periods, engine.calls):
            offset = (period.as_of - START).days + 1
            self.assertEqual(snapshot.historical_daily_demand, SPIKES[offset - 20:offset])
            self.assertEqual(snapshot.as_of, START + timedelta(days=offset - 1))
            self.assertEqual(period.realized_demand, SPIKES[offset:offset + 2])
            self.assertLess(snapshot.as_of, period.evaluation_start)
            self.assertEqual(period.evaluation_end, snapshot.as_of + timedelta(days=2))
            self.assertEqual(level, 0.95)

    def test_identical_history_and_service_assumptions(self):
        dataset = synthetic_dataset('clustered', days=48)
        result = run_backtest(demand=dataset.demand, start=dataset.start,
                              lead_time_days=3, history_days=12, service_level=0.95)
        first = result.periods[0]
        baseline = calculate_baseline(
            on_hand=0.0, historical_daily_demand=dataset.demand[:12], horizon=(),
            lead_time_days=3, service_factor=NormalDist().inv_cdf(0.95))
        self.assertEqual(first.baseline_safety_stock, baseline.conventional_safety_stock)
        self.assertAlmostEqual(first.expected_lead_time_demand, sum(dataset.demand[:12]) / 4)
        self.assertAlmostEqual(first.baseline_forecast,
                               first.expected_lead_time_demand + first.baseline_safety_stock)
        self.assertAlmostEqual(first.predictive_forecast,
                               first.expected_lead_time_demand + first.predictive_safety_stock)

    def test_clustered_spike_regression_metrics(self):
        summary = self.run_spikes().summary
        self.assertEqual((summary.total_origins, summary.comparable_origins,
                          summary.insufficient_history_origins), (19, 19, 0))
        self.assertEqual(summary.baseline_average_safety_stock, 21)
        self.assertEqual(summary.predictive_average_safety_stock, 36)
        expected = {
            'baseline_mean_absolute_error': 24.473684210526315,
            'predictive_mean_absolute_error': 37.89473684210526,
            'baseline_mean_error': 22.894736842105264,
            'predictive_mean_error': 37.89473684210526,
            'baseline_root_mean_square_error': 24.57534065727376,
            'predictive_root_mean_square_error': 38.93314107138301,
            'baseline_stockout_rate': 1 / 19,
            'predictive_stockout_rate': 0.0,
            'baseline_service_level_attainment': 18 / 19,
            'predictive_service_level_attainment': 1.0,
            'baseline_fill_rate': 0.9802631578947368,
            'predictive_fill_rate': 1.0,
            'baseline_average_inventory_exposure': 24.342105263157894,
            'predictive_average_inventory_exposure': 38.94736842105263,
        }
        for name, value in expected.items():
            with self.subTest(name=name):
                self.assertAlmostEqual(getattr(summary, name), value, places=9)
        self.assertLess(summary.predictive_stockout_rate, summary.baseline_stockout_rate)
        self.assertGreater(summary.predictive_average_inventory_exposure,
                           summary.baseline_average_inventory_exposure)

    def test_service_level_changes_buffers(self):
        ordinary = self.run_spikes(service_level=0.95).summary
        stricter = self.run_spikes(service_level=0.99).summary
        self.assertGreater(stricter.baseline_average_safety_stock,
                           ordinary.baseline_average_safety_stock)
        self.assertEqual(stricter.service_level, 0.99)

    def test_deterministic_and_read_only(self):
        demand = list(SPIKES)
        first = self.run_spikes(demand=demand)
        second = self.run_spikes(demand=demand)
        self.assertEqual(first, second)
        self.assertEqual(demand, list(SPIKES))
        with self.assertRaises(Exception):
            first.summary.service_level = 0.5

    def test_synthetic_datasets_are_reproducible(self):
        for kind in DATASET_KINDS:
            with self.subTest(kind=kind):
                first = synthetic_dataset(kind, days=60)
                second = synthetic_dataset(kind, days=60)
                self.assertEqual(first, second)
                self.assertEqual(len(first.demand), 60)
                self.assertTrue(first.assumptions)
        self.assertNotEqual(synthetic_dataset('steady', days=60).demand,
                            synthetic_dataset('steady', days=60, seed=1).demand)
        self.assertTrue(all(v == 0 for v in synthetic_dataset('zero', days=30).demand))

    def test_synthetic_dataset_validation(self):
        for kwargs in ({'kind': 'unknown'}, {'days': 0}, {'days': 2.0},
                       {'start': datetime(2025, 1, 1)}, {'seed': '1'}):
            options = {'kind': 'steady', 'days': 10, **kwargs}
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                synthetic_dataset(**options)

    def test_zero_demand_has_no_stockouts(self):
        result = run_backtest(demand=(0.0,) * 30, start=START,
                              lead_time_days=3, history_days=10)
        summary = result.summary
        self.assertEqual(summary.baseline_average_safety_stock, 0)
        self.assertEqual(summary.predictive_average_safety_stock, 0)
        self.assertEqual(summary.baseline_stockout_rate, 0)
        self.assertEqual(summary.predictive_stockout_rate, 0)
        self.assertEqual(summary.baseline_fill_rate, 1)
        self.assertEqual(summary.predictive_fill_rate, 1)
        self.assertEqual(summary.baseline_average_inventory_exposure, 0)
        self.assertTrue(any('No positive demand' in p.indicators[0] for p in result.periods))

    def test_intermittent_demand_is_reported(self):
        dataset = synthetic_dataset('intermittent', days=60)
        result = run_backtest(demand=dataset.demand, start=dataset.start,
                              lead_time_days=3, history_days=15)
        self.assertEqual(result.summary.comparable_origins, result.summary.total_origins)
        self.assertTrue(all(p.indicators and p.confidence == 'low' for p in result.periods))
        self.assertIn('At least half the observed days have zero demand.',
                      result.periods[0].indicators)

    def test_insufficient_history_leaves_predictive_metrics_undefined(self):
        dataset = synthetic_dataset('intermittent', days=24)
        result = run_backtest(demand=dataset.demand, start=dataset.start,
                              lead_time_days=4, history_days=7)
        summary = result.summary
        self.assertEqual(summary.total_origins, 14)
        self.assertEqual(summary.comparable_origins, 0)
        self.assertEqual(summary.insufficient_history_origins, 14)
        for name in ('predictive_average_safety_stock', 'predictive_mean_absolute_error',
                     'predictive_stockout_rate', 'predictive_service_level_attainment',
                     'predictive_average_inventory_exposure'):
            with self.subTest(name=name):
                self.assertIsNone(getattr(summary, name))
        self.assertTrue(all(p.predictive_safety_stock is None and
                            p.predictive_stockout is None for p in result.periods))

    def test_short_series_has_no_origins(self):
        result = run_backtest(demand=(1.0,) * 8, start=START,
                              lead_time_days=3, history_days=6)
        self.assertEqual(result.periods, ())
        self.assertEqual(result.summary.total_origins, 0)
        self.assertIsNone(result.summary.baseline_stockout_rate)

    def test_invalid_inputs(self):
        valid = dict(demand=(1.0, 2.0), start=START, lead_time_days=2, history_days=1)
        for changes in (
                {'demand': ()}, {'demand': (1.0, -2.0)}, {'demand': (True, 1.0)},
                {'demand': (float('nan'),)}, {'demand': (float('inf'),)}, {'demand': '12'},
                {'demand': ('2',)}, {'start': datetime(2025, 1, 1)},
                {'lead_time_days': 0}, {'lead_time_days': True}, {'history_days': 0},
                {'history_days': 1.5}, {'service_level': 1}, {'service_level': 0.49},
                {'service_level': True}, {'service_level': float('nan')},
                {'part_id': 0}, {'engine': object()},
                {'start': date.max, 'demand': (1.0, 2.0)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                run_backtest(**{**valid, **changes})

    def test_engine_must_honor_backtest_inputs(self):
        with self.assertRaisesRegex(ValueError, 'honor'):
            self.run_spikes(engine=MismatchedEngine())

    def test_assumptions_are_reported(self):
        summary = self.run_spikes().summary
        self.assertEqual(summary.assumptions, ASSUMPTIONS)
        self.assertTrue(any('no receipts' in text.lower() for text in summary.assumptions))


if __name__ == '__main__':
    import unittest
    unittest.main()
