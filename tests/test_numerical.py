import unittest
from datetime import date

from asysia_inventory import InventoryPeriod, calculate_baseline


class NumericalTests(unittest.TestCase):
    def calculate(self, **overrides):
        args = dict(on_hand=8, historical_daily_demand=(5,) * 7, lead_time_days=2,
                    horizon=(), minimum_order_qty=20)
        return calculate_baseline(**{**args, **overrides})

    def test_moq_applies_only_to_positive_shortage(self):
        for stock, expected in [(0, 20), (8, 20), (10, 0), (12, 0)]:
            self.assertEqual(self.calculate(on_hand=stock).suggested_order_qty, expected)
        self.assertEqual(self.calculate(lead_time_days=6).suggested_order_qty, 22)

    def test_zero_balance_is_not_a_stockout(self):
        day = date(2026, 12, 21)
        result = self.calculate(horizon=(InventoryPeriod(day, 8),))
        self.assertEqual(result.projected_balance, ((day, 0),))
        self.assertIsNone(result.first_stockout_date)

    def test_invalid_sequences_and_numeric_overflow(self):
        for args in (dict(historical_daily_demand=iter([1])), dict(horizon=iter([])),
                     dict(historical_daily_demand=b'1'), dict(horizon=[None]),
                     dict(on_hand=10**400), dict(lead_time_days=10**400),
                     dict(historical_daily_demand=[1e308, 1e308]),
                     dict(historical_daily_demand=[0, 1e308], service_factor=10)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.calculate(**args)

    def test_reject_invalid_quantities(self):
        for bad in (-1, float('inf'), float('nan'), True, None, 'invalid'):
            day = date(2026, 12, 21)
            for args in (dict(on_hand=bad), dict(service_factor=bad),
                         dict(minimum_order_qty=bad), dict(lead_time_days=bad),
                         dict(historical_daily_demand=(bad,)),
                         dict(horizon=(InventoryPeriod(day, bad),)),
                         dict(horizon=(InventoryPeriod(day, 0, bad),))):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    self.calculate(**args)
