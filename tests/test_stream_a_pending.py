"""Pending Stream A acceptance contracts (NOT implemented in this worktree).

These tests document the requested beta response contract. They are skipped
until Stream A defines/implements the interface. Do not invent API behavior.
"""
import unittest

PENDING = (
    "Pending Stream A: authenticated read-only prediction endpoint contract not "
    "implemented/defined in this worktree (no API behavior invented)."
)


@unittest.skip(PENDING)
class StreamAPredictionContractPending(unittest.TestCase):
    def test_prediction_includes_part_and_current_stock(self):
        # Expected (per beta brief): part identifier and current stock.
        self.fail("Stream A contract required")

    def test_prediction_includes_historical_demand_and_observation_period(self):
        # Expected: historical demand values and observation period metadata.
        self.fail("Stream A contract required")

    def test_prediction_includes_supplier_lead_time(self):
        # Expected: supplier lead time field.
        self.fail("Stream A contract required")

    def test_prediction_includes_conventional_safety_stock(self):
        # Expected: conventional safety stock value.
        self.fail("Stream A contract required")

    def test_prediction_includes_statistical_predictive_safety_stock(self):
        # Expected: statistical predictive safety stock value.
        self.fail("Stream A contract required")

    def test_prediction_includes_inventory_coverage_and_assumptions(self):
        # Expected: inventory coverage and calculation assumptions.
        self.fail("Stream A contract required")


@unittest.skip(PENDING)
class StreamAAuthAndValidationPending(unittest.TestCase):
    def test_authenticated_read_only_prediction_endpoint_contract(self):
        # Stream A must define auth scheme + endpoint shape; existing plugin uses
        # host DRF auth + ASYSIA_AUTHORIZED_SNAPSHOT provider.
        self.fail("Stream A contract required")

    def test_missing_history_unavailable_lead_time_permissions_invalid_qty_contract(self):
        # Exact error schema/status for the new endpoint must be defined by Stream A.
        self.fail("Stream A contract required")
