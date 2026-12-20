import unittest
from datetime import date, timedelta
from asysia_inventory import InventoryPeriod, calculate_baseline
from asysia_inventory.inventree_adapter import PartSnapshot


class StaticSnapshotSource:
    """Test fixture source only: proves callers can use a read-only adapter."""
    def __init__(self, snapshots):
        self._snapshots = {s.part_id: s for s in snapshots}

    def get_part_snapshot(self, part_id: int) -> PartSnapshot:
        return self._snapshots[part_id]


T0 = date(2026, 12, 21)
def period(d, demand, receipts=0):
    return InventoryPeriod(T0 + timedelta(days=d), demand, receipts)

class BaselineTests(unittest.TestCase):
    def test_stockout_and_future_receipts(self):
        result = calculate_baseline(on_hand=8, historical_daily_demand=[5]*8,
            horizon=[period(0,5), period(1,5), period(2,5,20)], lead_time_days=2)
        self.assertEqual(result.first_stockout_date, T0 + timedelta(days=1))
        self.assertEqual([v for _,v in result.projected_balance], [3, -2, 13])

    def test_constant_demand_has_zero_statistical_buffer(self):
        result = calculate_baseline(on_hand=3, historical_daily_demand=[2]*7,
            horizon=[], lead_time_days=3)
        self.assertEqual(result.conventional_safety_stock, 0)
        self.assertEqual(result.reorder_point, 6)
        self.assertEqual(result.suggested_order_qty, 3)

    def test_variable_demand_buffer_is_positive(self):
        result = calculate_baseline(on_hand=0, historical_daily_demand=[0,10]*5,
            horizon=[], lead_time_days=4)
        self.assertGreater(result.conventional_safety_stock, 0)

    def test_no_order_if_above_reorder_point(self):
        result = calculate_baseline(on_hand=1000, historical_daily_demand=[1,2,3],
            horizon=[], lead_time_days=3)
        self.assertFalse(result.reorder_suggested)

    def test_minimum_order_quantity(self):
        result = calculate_baseline(on_hand=0, historical_daily_demand=[1,1,1],
            horizon=[], lead_time_days=1, minimum_order_qty=20)
        self.assertEqual(result.suggested_order_qty,20)

    def test_invalid_or_unsorted_inputs(self):
        args = dict(on_hand=1, historical_daily_demand=[1], horizon=[], lead_time_days=1)
        with self.assertRaises(ValueError): calculate_baseline(**{**args,'historical_daily_demand':[-1]})
        with self.assertRaises(ValueError): calculate_baseline(**{**args,'lead_time_days':0})
        with self.assertRaises(ValueError): calculate_baseline(**{**args,'horizon':[period(2,1),period(1,1)]})
        with self.assertRaises(ValueError): calculate_baseline(**{**args,'horizon':[period(1,1),period(1,1)]})

    def test_inputs_not_mutated(self):
        observations=[2,3,4]
        horizon=[period(0,2)]
        calculate_baseline(on_hand=6,historical_daily_demand=observations,horizon=horizon,lead_time_days=2)
        self.assertEqual(observations,[2,3,4])
        self.assertEqual(len(horizon),1)

    def test_static_adapter_is_read_only(self):
        snap=PartSnapshot(42,T0,12,(1,2,3),(period(1,3),),3)
        source=StaticSnapshotSource([snap])
        self.assertEqual(source.get_part_snapshot(42),snap)
        with self.assertRaises(KeyError):source.get_part_snapshot(43)

if __name__ == '__main__': unittest.main()
