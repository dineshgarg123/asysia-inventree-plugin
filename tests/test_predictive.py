"""Offline empirical engine tests with independently specified expectations."""
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta
from statistics import NormalDist
from unittest import TestCase
from unittest.mock import Mock

from asysia_inventory import InventoryPeriod, calculate_baseline
from asysia_inventory.history import HistoricalDemandSource, HistoryScope
from asysia_inventory.inventree_adapter import PartSnapshot
from asysia_inventory.predictive import EmpiricalSafetyStockEngine, SafetyStockEngine

DAY = date(2025, 4, 1)
SNAP = PartSnapshot(7, DAY, 8, (5,) * 30, (), 2)


class PredictionTests(TestCase):
    def setUp(self):
        self.engine: SafetyStockEngine = EmpiricalSafetyStockEngine()

    def predict(self, history, **changes):
        return self.engine.predict(replace(SNAP, historical_daily_demand=history, **changes))

    def test_constant_mean_projection(self):
        result = self.engine.predict(SNAP)
        self.assertEqual((result.baseline_safety_stock, result.predictive_safety_stock), (0, 0))
        self.assertEqual(result.projected_balance, ((date(2025, 4, 2), 3), (date(2025, 4, 3), -2)))
        self.assertEqual(result.projected_stockout_date, date(2025, 4, 3))
        self.assertEqual(result.window_count, 29)
        self.assertTrue(result.assumptions)

    def test_clustering_changes_predictive_buffer(self):
        alternating = self.predict((0, 10) * 16)
        clustered = self.predict((0, 0, 10, 10) * 8)
        for result in (alternating, clustered):
            self.assertEqual(result.expected_lead_time_demand, 10)
            self.assertEqual(result.daily_standard_deviation, 5)
            self.assertEqual(result.baseline_safety_stock, 12)
        self.assertEqual(alternating.predictive_safety_stock, 0)
        self.assertEqual(clustered.predictive_safety_stock, 10)

    def test_service_level_rank_and_baseline(self):
        snap = replace(SNAP, historical_daily_demand=tuple(range(1, 21)), lead_time_days=1)
        for level, quantile, stock in ((0.5, 10, 0), (0.90, 18, 8), (0.95, 19, 9), (0.99, 20, 10)):
            with self.subTest(level=level):
                result = self.engine.predict(snap, service_level=level)
                self.assertEqual(result.lead_time_quantile, quantile)
                self.assertEqual(result.predictive_safety_stock, stock)
                baseline = calculate_baseline(
                    on_hand=8, historical_daily_demand=snap.historical_daily_demand,
                    horizon=(), lead_time_days=1, service_factor=NormalDist().inv_cdf(level))
                self.assertEqual(result.baseline_safety_stock, baseline.conventional_safety_stock)

    def test_intermittent_tail(self):
        result = self.predict((0,) * 28 + (15, 10))
        self.assertEqual(result.positive_demand_days, 2)
        self.assertEqual(result.confidence, 'low')
        self.assertEqual(result.lead_time_quantile, 15)
        self.assertEqual(result.predictive_safety_stock, 14)
        self.assertEqual(result.baseline_safety_stock, 8)
        self.assertTrue(result.indicators)

    def test_zero_and_missing_are_distinct(self):
        result = self.predict((0,) * 90, on_hand=0)
        self.assertEqual(result.predictive_safety_stock, 0)
        self.assertEqual(result.confidence, 'low')
        self.assertIsNone(result.projected_stockout_date)
        with self.assertRaises(ValueError):
            self.predict(())

    def test_confidence_changes_with_tail_support(self):
        snap = replace(SNAP, historical_daily_demand=(1, 4, 7) * 30)
        self.assertEqual(self.engine.predict(snap).confidence, 'moderate')
        self.assertEqual(self.engine.predict(snap, service_level=0.99).confidence, 'low')

    def test_history_thresholds(self):
        for days, lead in ((1, 1), (6, 2), (7, 4), (30, 31)):
            result = self.predict((3,) * days, lead_time_days=lead)
            self.assertEqual(result.confidence, 'insufficient')
            self.assertEqual(result.baseline_safety_stock, 0)
            self.assertIsNone(result.predictive_safety_stock)
            self.assertIsNone(result.lead_time_quantile)
            self.assertFalse(result.projected_balance)
        self.assertEqual(self.predict((3,) * 8, lead_time_days=4).predictive_safety_stock, 0)

    def test_supplied_receipts_and_no_implicit_replenishment(self):
        horizon = (InventoryPeriod(DAY, 8), InventoryPeriod(DAY + timedelta(days=1), 5, 2),
                   InventoryPeriod(DAY + timedelta(days=2), 1, 20))
        result = self.predict((2,) * 3, scheduled_horizon=horizon)
        self.assertEqual([x for _, x in result.projected_balance], [0, -3, 16])
        self.assertEqual(result.projected_stockout_date, DAY + timedelta(days=1))
        self.assertEqual(result.confidence, 'insufficient')

    def test_fractional_zero_is_not_a_stockout(self):
        result = self.predict((0.1,) * 30, on_hand=0.3, lead_time_days=3)
        self.assertEqual(result.projected_balance[-1][1], 0)
        self.assertIsNone(result.projected_stockout_date)
        self.assertEqual(result.predictive_safety_stock, 0)

    def test_invalid_service_targets(self):
        for level in (True, None, '95%', 95, 1, 0.49, -1, float('nan'), float('inf')):
            with self.subTest(level=level), self.assertRaises(ValueError):
                self.engine.predict(SNAP, service_level=level)

    def test_bad_snapshot_fields(self):
        for key, values in (
            ('lead_time_days', (0, None, 2.5, False, -1)),
            ('lead_time_assumption', (True, '', '  ', 'a\nb', 'x' * 257)),
            ('part_id', (0, True, None)),
            ('as_of', (None, datetime(2025, 4, 1))),
            ('on_hand', (None, True, -1, float('inf'))),
            ('historical_daily_demand', (None, (True,), (-1,), (float('nan'),), ('2',))),
        ):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.engine.predict(replace(SNAP, **{key: value}))

    def test_bad_horizon(self):
        period = InventoryPeriod(DAY, 2)
        for periods in (None, (None,), (period, period), (InventoryPeriod(DAY, -1),),
                        (InventoryPeriod(DAY, 1, -2),), (InventoryPeriod(DAY - timedelta(days=1), 1),)):
            with self.subTest(periods=periods), self.assertRaises(ValueError):
                self.engine.predict(replace(SNAP, scheduled_horizon=periods))

    def test_overflow(self):
        for snap in (replace(SNAP, as_of=date.max), replace(SNAP, historical_daily_demand=(1e308,) * 30)):
            with self.assertRaises(ValueError):
                self.engine.predict(snap)

    def test_deterministic_and_read_only(self):
        original = replace(SNAP)
        result = self.engine.predict(SNAP)
        self.assertEqual(result, self.engine.predict(SNAP))
        self.assertEqual(original, SNAP)
        with self.assertRaises(FrozenInstanceError):
            result.predictive_safety_stock = 123

    def test_authorized_history_to_prediction(self):
        client = Mock()
        client._iter_part_audit.return_value = [
            dict(pk=i, object_pk=str(i), model_type='stock.stockitem',
                 parent_model_type='part.part', parent_object_pk='7',
                 timestamp='2025-03-31T12:00:00Z', action=1, event_type=60,
                 changes={'location': [9, None]}, deltas={'salesorder': {'pk': 1}, 'quantity': qty})
            for i, qty in ((1, 15), (2, 10))]
        client._iter_sales_allocations.return_value = [
            dict(pk=i, item=i, part=7, order=1, quantity=qty, shipment=i,
                 shipment_detail=dict(pk=i, order=1, shipment_date=day))
            for i, qty, day in ((1, 15, '2025-03-30'), (2, 10, '2025-03-31'))]
        raw = replace(SNAP, historical_daily_demand=())
        scope = HistoryScope(raw, DAY - timedelta(days=30), frozenset({9}))
        source = HistoricalDemandSource(client, lambda pk: scope if pk == 7 else None, days=30)
        result = self.engine.predict(source.get_part_snapshot(7))
        self.assertEqual(result.predictive_safety_stock, 14)
        self.assertEqual(result.history_days, 30)
        self.assertEqual(result.part_id, 7)
        with self.assertRaises(PermissionError):
            source.get_part_snapshot(8)
        self.assertEqual(len(client.method_calls), 2)

    def test_rare_spike_beyond_target_percentile(self):
        snap = replace(SNAP, historical_daily_demand=(0,) * 29 + (20,))
        ordinary = self.engine.predict(snap)
        self.assertEqual(ordinary.lead_time_quantile, 0)
        self.assertEqual(ordinary.confidence, 'low')
        self.assertTrue(any('spikes' in warning for warning in ordinary.indicators))
        stricter = self.engine.predict(snap, service_level=0.99)
        self.assertEqual(stricter.lead_time_quantile, 20)
        self.assertEqual(stricter.predictive_safety_stock, 19)
