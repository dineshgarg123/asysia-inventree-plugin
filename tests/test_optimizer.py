"""Deterministic unit tests for service-level buffer optimization."""
from datetime import date, datetime, timedelta
from unittest import TestCase

from asysia_inventory.backtest import synthetic_dataset
from asysia_inventory.optimizer import (
    OPTIMIZATION_ASSUMPTIONS, FixedBufferEngine, optimize_safety_stock,
)

START = date(2025, 1, 1)
BASE = dict(train_days=20, validation_days=20, history_days=10,
            lead_time_days=3, service_level=0.95, service_metric='cycle')


class RecordingEngine:
    def __init__(self, buffer, recorder):
        self.buffer = buffer
        self.recorder = recorder
        self.engine = FixedBufferEngine(buffer)

    def predict(self, snapshot, *, service_level=0.95):
        self.recorder.calls.append((self.buffer, snapshot, service_level))
        return self.engine.predict(snapshot, service_level=service_level)


class RecordingFactory:
    def __init__(self):
        self.calls = []
        self.buffers = []

    def __call__(self, buffer):
        self.buffers.append(buffer)
        return RecordingEngine(buffer, self)


class OptimizerTests(TestCase):
    def optimize(self, kind='steady', **changes):
        dataset = synthetic_dataset(kind, days=60, seed=3554)
        options = {**BASE, **changes}
        return optimize_safety_stock(demand=dataset.demand, start=dataset.start, **options), dataset

    def methods(self, result, window='held_out_methods'):
        return {method.method: method for method in getattr(result, window)}

    def test_zero_demand_selects_zero_buffer(self):
        result, _ = self.optimize('zero')
        self.assertTrue(result.feasible)
        self.assertEqual(result.selected_buffer, 0)
        self.assertEqual(result.selected_metric_attainment, 1.0)
        methods = self.methods(result)
        self.assertEqual(set(methods), {'baseline', 'predictive', 'optimized'})
        for method in methods.values():
            self.assertEqual(method.cycle_service, 1.0)
            self.assertEqual(method.unit_fill_rate, 1.0)
            self.assertEqual(method.average_inventory_exposure, 0.0)
            self.assertEqual(method.stockout_frequency, 0.0)
            self.assertEqual(method.cycle_service_standard_error, 0.0)
            self.assertEqual(method.sample_size, 18)

    def test_steady_cycle_regression(self):
        result, _ = self.optimize('steady')
        self.assertTrue(result.feasible)
        self.assertEqual(result.selected_buffer, 2)
        self.assertEqual(result.selected_metric_attainment, 1.0)
        self.assertEqual(result.other_metric_attainment, 1.0)
        self.assertEqual((result.validation_sample_size, result.test_sample_size), (18, 18))
        methods = self.methods(result)
        optimized = methods['optimized']
        self.assertAlmostEqual(optimized.cycle_service, 17 / 18)
        self.assertAlmostEqual(optimized.unit_fill_rate, 0.9988095238095238)
        self.assertAlmostEqual(optimized.average_inventory_exposure, 5.9907407407407405)
        self.assertAlmostEqual(optimized.stockout_frequency, 1 / 18)
        self.assertAlmostEqual(optimized.planned_cover_mae, 1.9444444444444444)
        self.assertAlmostEqual(methods['baseline'].average_inventory_exposure, 6.37962962962963)
        self.assertAlmostEqual(methods['predictive'].cycle_service, 16 / 18)

    def test_cycle_and_fill_targets_are_not_interchangeable(self):
        result, _ = self.optimize('steady', service_metric='fill')
        self.assertTrue(result.feasible)
        self.assertEqual(result.selected_buffer, 0)
        self.assertAlmostEqual(result.selected_metric_attainment, 0.9764957264957265)
        self.assertAlmostEqual(result.other_metric_attainment, 11 / 18)
        optimized = self.methods(result)['optimized']
        self.assertAlmostEqual(optimized.unit_fill_rate, 0.9555860805860806)
        self.assertAlmostEqual(optimized.cycle_service, 0.5)

    def test_exact_fill_rate_boundary_qualifies(self):
        demand = (0.0,) * 20 + (1.0, 1.0) + (0.0,) * 4
        result = optimize_safety_stock(
            demand=demand, start=START, service_level=0.5, service_metric='fill',
            train_days=20, validation_days=2, history_days=10, lead_time_days=2,
            candidates=(0, 1))
        self.assertTrue(result.feasible)
        self.assertEqual(result.selected_buffer, 1)
        self.assertEqual(result.selected_metric_attainment, 0.5)
        self.assertEqual(result.other_metric_attainment, 0.0)

    def test_service_targets_change_selected_buffer(self):
        cycle = [self.optimize(kind, service_level=level)[0].selected_buffer
                 for kind in ('intermittent', 'spiky') for level in (0.90, 0.95, 0.98)]
        self.assertEqual(cycle[:3], [5, 8, 8])
        self.assertEqual(cycle[3:], [17, 18, 18])
        fill = [self.optimize('intermittent', service_metric='fill', service_level=level)[0]
                .selected_buffer for level in (0.90, 0.95, 0.98)]
        self.assertEqual(fill, [2, 3, 4])

    def test_minimum_qualifying_candidate_is_selected(self):
        result, _ = self.optimize('steady', candidates=(0, 1, 2, 3, 4))
        self.assertEqual(result.selected_buffer, 2)
        qualifying = [item.buffer for item in result.candidates if item.qualifies]
        self.assertEqual(qualifying[0], result.selected_buffer)

    def test_infeasible_candidate_set_reports_failure(self):
        result, _ = self.optimize('steady', candidates=(0,))
        self.assertFalse(result.feasible)
        self.assertIsNone(result.selected_buffer)
        self.assertIsNone(result.selected_metric_attainment)
        self.assertIn('No candidate met cycle target 0.95', result.infeasibility_reason)
        self.assertNotIn('optimized', self.methods(result))
        self.assertEqual([item.method for item in result.held_out_tradeoffs], ['predictive'])

    def test_clustered_validation_may_be_infeasible(self):
        result, _ = self.optimize('clustered')
        self.assertFalse(result.feasible)
        self.assertIsNone(result.selected_buffer)
        self.assertGreater(result.candidate_count, 1)
        self.assertEqual(result.test_sample_size, 18)

    def test_held_out_demand_cannot_change_selection(self):
        chosen, dataset = self.optimize('steady')
        changed = list(dataset.demand)
        for index in range(40, len(changed)):
            changed[index] = 30.0
        other = optimize_safety_stock(demand=changed, start=dataset.start, **BASE)
        self.assertEqual(other.selected_buffer, chosen.selected_buffer)
        self.assertEqual(other.candidates, chosen.candidates)
        self.assertNotEqual(other.held_out_methods, chosen.held_out_methods)

    def test_engine_inputs_never_include_evaluation_demand(self):
        recorder = RecordingFactory()
        result, dataset = self.optimize('steady', engine_factory=recorder)
        self.assertTrue(result.feasible)
        selected = result.selected_buffer
        validation_end = START + timedelta(days=39)
        test_calls = 0
        for buffer, snapshot, level in recorder.calls:
            offset = (snapshot.as_of - START).days + 1
            self.assertEqual(level, 0.95)
            self.assertEqual(snapshot.historical_daily_demand,
                             dataset.demand[offset - 10:offset])
            self.assertEqual(snapshot.as_of, START + timedelta(days=offset - 1))
            self.assertLess(snapshot.as_of, START + timedelta(days=offset))
            if snapshot.as_of >= validation_end:
                self.assertEqual(buffer, selected)
                test_calls += 1
        self.assertEqual(test_calls, result.test_sample_size)
        self.assertEqual(recorder.buffers.count(selected), 2)

    def test_tradeoffs_are_reported_against_baseline(self):
        result, _ = self.optimize('spiky')
        tradeoffs = {item.method: item for item in result.held_out_tradeoffs}
        optimized = tradeoffs['optimized']
        self.assertGreater(optimized.inventory_delta, 0)
        self.assertLess(optimized.stockout_rate_delta, 0)
        self.assertAlmostEqual(optimized.inventory_units_per_service_point, 0.49833333333333346)
        self.assertEqual(tradeoffs['predictive'].stockout_rate_delta, 0.0)

    def test_all_scenario_kinds_run(self):
        for kind in ('steady', 'intermittent', 'clustered', 'spiky', 'zero'):
            with self.subTest(kind=kind):
                result, _ = self.optimize(kind)
                self.assertGreaterEqual(result.candidate_count, 1)
                self.assertEqual(len(result.validation_methods), 3 if result.feasible else 2)
                self.assertTrue(result.held_out_tradeoffs)
                self.assertEqual(result.assumptions, OPTIMIZATION_ASSUMPTIONS)

    def test_deterministic_and_read_only(self):
        demand = list(synthetic_dataset('clustered', days=60, seed=3554).demand)
        first, _ = self.optimize('clustered')
        second = optimize_safety_stock(demand=demand, start=START, **BASE)
        self.assertEqual(first, second)
        self.assertEqual(demand, list(synthetic_dataset('clustered', days=60, seed=3554).demand))
        with self.assertRaises(Exception):
            first.selected_buffer = 5

    def test_invalid_fixed_buffer_engine(self):
        for buffer in (-1, 1.5, True, None):
            with self.subTest(buffer=buffer), self.assertRaises(ValueError):
                FixedBufferEngine(buffer)

    def test_invalid_configurations(self):
        valid = dict(demand=(1.0,) * 60, start=START, **BASE)
        for changes in (
                {'demand': ()}, {'demand': (1.0, -2.0)}, {'demand': (True, 1.0)},
                {'start': datetime(2025, 1, 1)}, {'service_level': 1.0},
                {'service_level': 0.49}, {'service_level': float('nan')},
                {'service_metric': 'unit'}, {'lead_time_days': 0}, {'history_days': 6},
                {'train_days': 5}, {'validation_days': 2}, {'part_id': 0},
                {'max_buffer': -1}, {'engine_factory': object()},
                {'candidates': ()}, {'candidates': (0, 1.5)}, {'candidates': (0, -1)},
                {'candidates': (True,)}, {'candidates': (0, 5), 'max_buffer': 4},
                {'demand': (1.0,) * 41}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                optimize_safety_stock(**{**valid, **changes})
        with self.assertRaises(ValueError):
            self.optimize('spiky', max_buffer=1)


if __name__ == '__main__':
    import unittest
    unittest.main()
