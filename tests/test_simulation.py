"""Deterministic regression tests for replenishment and lead-time simulation."""
from datetime import date, datetime, timedelta
from unittest import TestCase

from asysia_inventory.backtest import synthetic_dataset
from asysia_inventory.simulation import (
    ConventionalPolicy, OptimizedPolicy, PredictivePolicy, SupplierScenario,
    compare_policies, optimized_buffer, simulate, supplier_scenario,
)

START = date(2025, 1, 1)
DATA = synthetic_dataset('steady', days=60, seed=3554)


class SimulationTests(TestCase):
    def common(self, **changes):
        options = dict(demand=DATA.demand, start=DATA.start, opening_on_hand=20.0,
                       history_days=15, simulation_start_offset=40, lead_time_days=3,
                       mode='backorder')
        options.update(changes)
        return options

    def stable(self, **changes):
        options = dict(max_orders=20, base_lead=3, seed=3554)
        options.update(changes)
        return supplier_scenario('stable', **options)

    def test_supplier_scenarios_are_seeded(self):
        for name in ('stable', 'variable', 'delayed'):
            first = supplier_scenario(name, max_orders=12, seed=7)
            second = supplier_scenario(name, max_orders=12, seed=7)
            self.assertEqual(first, second)
            self.assertEqual(len(first.lead_times), 12)
            self.assertTrue(all(isinstance(lead, int) and lead > 0
                                for lead in first.lead_times))
        self.assertEqual(supplier_scenario('stable', max_orders=5).lead_times, (3,) * 5)
        self.assertNotEqual(supplier_scenario('variable', max_orders=12, seed=1).lead_times,
                            supplier_scenario('variable', max_orders=12, seed=2).lead_times)
        with self.assertRaises(ValueError):
            supplier_scenario('unknown', max_orders=5)
        with self.assertRaises(ValueError):
            supplier_scenario('stable', max_orders=0)
        with self.assertRaises(ValueError):
            supplier_scenario('stable', max_orders=5, base_lead=0)
        with self.assertRaises(ValueError):
            supplier_scenario('stable', max_orders=5, seed='1')

    def test_invalid_supplier_leads_and_receipt_overflow(self):
        for lead in (False, 0, -1, 1.5, 10**20):
            with self.assertRaises(ValueError):
                SupplierScenario('explicit', (lead,), 1, ())
        with self.assertRaisesRegex(ValueError, 'Receipt date'):
            simulate(supplier=self.stable(base_lead=30), policy=ConventionalPolicy(),
                     **self.common(start=date.max - timedelta(days=59)))

    def test_steady_stable_lead_regression(self):
        results = compare_policies(
            policies=(ConventionalPolicy(), PredictivePolicy(), OptimizedPolicy(2)),
            supplier=self.stable(), **self.common())
        conventional, predictive, optimized = results
        self.assertEqual([item.policy for item in results],
                         ['conventional', 'predictive', 'optimized'])
        self.assertEqual(conventional.total_purchase_orders, 6)
        self.assertEqual(conventional.total_ordered_quantity, 88)
        self.assertEqual(conventional.total_receipts, 73)
        self.assertAlmostEqual(conventional.average_on_hand, 10.3)
        self.assertAlmostEqual(conventional.average_inventory_position, 22.0)
        self.assertAlmostEqual(conventional.average_on_order, 11.7)
        self.assertAlmostEqual(conventional.holding_cost, 2.06)
        self.assertEqual(predictive.total_ordered_quantity, 87)
        self.assertAlmostEqual(predictive.average_on_hand, 10.2)
        self.assertEqual(optimized.total_ordered_quantity, 87)
        for result in results:
            self.assertEqual(result.stockout_days, 0)
            self.assertEqual(result.cycle_service, 1.0)
            self.assertEqual(result.unit_fill_rate, 1.0)
            self.assertAlmostEqual(result.inventory_conservation_error, 0.0)

    def test_inventory_conservation_and_no_negative_on_hand(self):
        for kind in ('steady', 'intermittent', 'clustered', 'spiky', 'zero'):
            for regime in ('stable', 'variable', 'delayed'):
                with self.subTest(kind=kind, regime=regime):
                    data = synthetic_dataset(kind, days=60, seed=3554)
                    supplier = supplier_scenario(regime, max_orders=30, seed=3554)
                    result = simulate(supplier=supplier, policy=ConventionalPolicy(),
                                      **self.common(demand=data.demand, start=data.start))
                    self.assertAlmostEqual(result.inventory_conservation_error, 0.0)
                    self.assertTrue(all(state.closing_on_hand >= 0
                                        for state in result.days))
                    self.assertEqual(result.total_demand, sum(state.demand
                                                              for state in result.days))

    def test_receipt_accounting_and_no_duplicate_orders(self):
        result = simulate(supplier=self.stable(), policy=ConventionalPolicy(),
                          **self.common())
        orders = [order for state in result.days for order in state.orders_placed]
        self.assertTrue(orders)
        last_day = result.days[-1].day
        for order in orders:
            self.assertIsInstance(order.quantity, int)
            self.assertEqual(order.receipt_day, order.order_day + timedelta(days=3))
        received = [order for order in orders if order.receipt_day <= last_day]
        for order in received:
            receipt = next(state for state in result.days if state.day == order.receipt_day)
            self.assertEqual(receipt.receipts, order.quantity)
            self.assertEqual(receipt.demand, DATA.demand[(receipt.day - START).days])
        for index, order in enumerate(orders):
            self.assertFalse(any(order.order_day < earlier.receipt_day
                                 for earlier in orders[:index]))
            self.assertFalse(any(len(state.orders_placed) > 1 for state in result.days))
        self.assertEqual(result.total_receipts, sum(order.quantity for order in received))

    def test_zero_demand_has_no_orders_or_stockouts(self):
        demand = (0.0,) * 60
        result = simulate(supplier=self.stable(), policy=ConventionalPolicy(),
                          **self.common(demand=demand, opening_on_hand=20.0))
        self.assertEqual(result.total_purchase_orders, 0)
        self.assertEqual(result.stockout_days, 0)
        self.assertEqual(result.unit_fill_rate, 1.0)
        self.assertEqual(result.total_demand, 0)
        self.assertAlmostEqual(result.average_on_hand, 20.0)
        self.assertAlmostEqual(result.holding_cost, 20 * 0.01 * 20)

    def test_lost_sales_and_backorder_modes_are_distinct(self):
        demand = (0.0,) * 15 + (20.0,) + (0.0,) * 24
        supplier = self.stable(max_orders=5)
        common = self.common(demand=demand, opening_on_hand=0.0, minimum_order_qty=0,
                             simulation_start_offset=15)
        lost = simulate(supplier=supplier, policy=ConventionalPolicy(),
                        **{**common, 'mode': 'lost_sales'})
        backlog = simulate(supplier=supplier, policy=ConventionalPolicy(),
                           **{**common, 'mode': 'backorder'})
        self.assertEqual(lost.total_lost, 20)
        self.assertEqual(lost.total_served, 0)
        self.assertEqual(lost.total_backordered, 0)
        self.assertEqual(lost.ending_backorders, 0)
        self.assertGreater(backlog.total_backordered, 0)
        self.assertEqual(backlog.total_lost, 0)
        self.assertEqual(backlog.total_served, 20)
        self.assertEqual(backlog.ending_backorders, 0)
        self.assertAlmostEqual(lost.inventory_conservation_error, 0.0)
        self.assertAlmostEqual(backlog.inventory_conservation_error, 0.0)

    def test_backorder_settlement_uses_receipts(self):
        demand = (0.0,) * 15 + (20.0,) + (0.0,) * 24
        result = simulate(supplier=self.stable(max_orders=5),
                          policy=ConventionalPolicy(),
                          **self.common(demand=demand, opening_on_hand=0.0, simulation_start_offset=15))
        settlement = next(state for state in result.days if state.settled_backorders > 0)
        self.assertAlmostEqual(settlement.settled_backorders, 20)
        self.assertAlmostEqual(settlement.served, 20)
        self.assertAlmostEqual(settlement.closing_on_hand, 0)
        self.assertAlmostEqual(settlement.backorders, 0)
        self.assertAlmostEqual(result.total_served, 20)

    def test_variable_and_delayed_supplier_receipts(self):
        demand = (0.0,) * 15 + (20.0,) + (0.0,) * 4 + (20.0,) + (0.0,) * 15
        supplier = SupplierScenario('explicit', (2, 5, 2, 5, 2, 5), 1, ())
        result = simulate(supplier=supplier, policy=ConventionalPolicy(),
                          **self.common(demand=demand, opening_on_hand=0.0, simulation_start_offset=15))
        orders = [order for state in result.days for order in state.orders_placed]
        self.assertEqual([order.lead_time_days for order in orders[:2]], [2, 5])
        self.assertEqual(orders[0].receipt_day - orders[0].order_day, timedelta(days=2))
        self.assertEqual(orders[1].receipt_day - orders[1].order_day, timedelta(days=5))
        self.assertTrue(all(state.closing_on_hand >= 0 for state in result.days))
        self.assertAlmostEqual(result.inventory_conservation_error, 0.0)

    def test_forecast_stockout_is_not_actual_stockout(self):
        demand = (5.0,) * 60
        result = simulate(supplier=self.stable(), policy=PredictivePolicy(),
                          **self.common(demand=demand, opening_on_hand=20.0))
        self.assertTrue(any(day is not None for day in result.forecast_stockout_dates))
        self.assertEqual(result.stockout_days, 0)

    def test_minimum_order_quantity_and_integer_units(self):
        result = simulate(supplier=self.stable(), policy=OptimizedPolicy(4),
                          **self.common(minimum_order_qty=12))
        orders = [order for state in result.days for order in state.orders_placed]
        self.assertTrue(orders)
        self.assertTrue(all(type(order.quantity) is int and order.quantity >= 12
                            for order in orders))

    def test_optimized_buffer_uses_training_validation_only(self):
        steady = synthetic_dataset('steady', days=60, seed=3554)
        clustered = synthetic_dataset('clustered', days=60, seed=3554)
        self.assertEqual(optimized_buffer(
            demand=steady.demand, start=steady.start, service_level=0.95,
            train_days=20, validation_days=20, history_days=10, lead_time_days=3), 2)
        self.assertIsNone(optimized_buffer(
            demand=clustered.demand, start=clustered.start, service_level=0.95,
            train_days=20, validation_days=20, history_days=10, lead_time_days=3))

    def test_supplier_exhaustion_is_rejected(self):
        demand = (0.0,) * 15 + (20.0,) + (0.0,) * 4 + (20.0,) + (0.0,) * 15
        with self.assertRaises(ValueError):
            simulate(supplier=self.stable(max_orders=1), policy=ConventionalPolicy(),
                     **self.common(demand=demand, opening_on_hand=0.0, simulation_start_offset=15))

    def test_deterministic_and_read_only(self):
        first = simulate(supplier=self.stable(), policy=ConventionalPolicy(), **self.common())
        second = simulate(supplier=self.stable(), policy=ConventionalPolicy(), **self.common())
        self.assertEqual(first, second)
        self.assertEqual(DATA.demand, synthetic_dataset('steady', days=60, seed=3554).demand)
        with self.assertRaises(Exception):
            first.stockout_days = 5

    def test_invalid_configurations(self):
        valid = self.common()
        for changes in (
                {'demand': ()}, {'demand': (1.0, -1.0)}, {'demand': (True, 1.0)},
                {'start': datetime(2025, 1, 1)}, {'opening_on_hand': -1},
                {'opening_on_hand': float('nan')}, {'supplier': object()},
                {'policy': object()}, {'history_days': 0}, {'simulation_start_offset': 5},
                {'simulation_start_offset': 60}, {'lead_time_days': 0},
                {'service_level': 1.0}, {'service_level': float('nan')},
                {'minimum_order_qty': -1}, {'minimum_order_qty': True},
                {'mode': 'unknown'}, {'holding_cost_per_unit_day': -1},
                {'shortage_cost_per_unit': float('inf')},
                {'backorder_cost_per_unit_day': None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                options = {**valid, 'supplier': self.stable(),
                           'policy': ConventionalPolicy(), **changes}
                simulate(**options)
        with self.assertRaises(ValueError):
            compare_policies(policies=(), supplier=self.stable(), **valid)
        with self.assertRaises(ValueError):
            OptimizedPolicy(-1)


if __name__ == '__main__':
    import unittest
    unittest.main()
