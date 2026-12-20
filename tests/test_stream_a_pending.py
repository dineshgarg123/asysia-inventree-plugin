"""Merged prediction contracts exercised through the offline host stand-in."""
import unittest
from dataclasses import replace
from unittest.mock import Mock

from tests.test_plugin import PluginFixture


class PredictionContracts(PluginFixture, unittest.TestCase):
    def prediction(self):
        self.provide(history=(0,) * 28 + (15, 10))
        result = self.call()
        self.assertEqual(result.status_code, 200)
        return result.data

    def test_part_and_current_stock(self):
        data = self.prediction()
        self.assertEqual((data['part_id'], data['on_hand']), (4, 3))

    def test_history_and_observation_period(self):
        data = self.prediction()
        self.assertEqual(data['historical_daily_demand'], [0] * 28 + [15, 10])
        self.assertEqual((data['as_of'], data['history_days']), (self.day, 30))

    def test_supplier_lead_time(self):
        self.assertEqual(self.prediction()['lead_time_days'], 2)

    def test_conventional_safety_stock(self):
        self.assertEqual(self.prediction()['baseline_safety_stock'], 8)

    def test_statistical_predictive_safety_stock(self):
        data = self.prediction()
        self.assertEqual((data['predictive_safety_stock'], data['window_count']), (14, 29))

    def test_assumptions(self):
        self.assertIn('Complete consecutive daily observations with a fixed lead time.',
                      self.prediction()['assumptions'])

    @unittest.skip('StockPrediction defines no inventory coverage metric or units')
    def test_inventory_coverage(self):
        self.fail('Define coverage units and zero-demand behavior before activation')

    def test_authenticated_read_only(self):
        self.provide(history=(2,) * 7)
        for flag in ('is_authenticated', 'is_active'):
            setattr(self.request.user, flag, False)
            for route in self.routes:
                self.assertEqual(self.call(route).status_code, 404)
            setattr(self.request.user, flag, True)
        self.request.method = 'POST'
        self.assertEqual(self.call().status_code, 405)
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT.assert_not_called()

    def test_invalid_inputs_and_denial(self):
        for inputs in (dict(history=()), dict(lead=None), dict(history=(-1,) * 7)):
            self.provide(**inputs)
            self.assertEqual(self.call().status_code, 422)
        self.settings.ASYSIA_AUTHORIZED_SNAPSHOT = Mock(side_effect=PermissionError)
        self.assertEqual(self.call().status_code, 404)

    def test_grant_must_match_user_part_and_locations(self):
        self.provide(history=(1,) * 7)
        provider = self.settings.ASYSIA_AUTHORIZED_SNAPSHOT
        grant = provider.return_value
        for bad in (replace(grant, user=object()), replace(grant, locations=frozenset()),
                    replace(grant, locations=frozenset({True})),
                    replace(grant, snapshot=replace(grant.snapshot, part_id=4.0))):
            provider.return_value = bad
            for route in self.routes:
                result = self.call(route)
                self.assertEqual(result.status_code, 404)
                self.assertIsNone(result.data)

    def test_malformed_provider_fails_closed(self):
        self.provide(history=(1,) * 7)
        provider = self.settings.ASYSIA_AUTHORIZED_SNAPSHOT
        grant = provider.return_value
        for bad in (grant.snapshot, {}, replace(grant, snapshot=object())):
            provider.return_value = bad
            with self.assertLogs(self.module.__name__, 'ERROR') as logs:
                response = self.call()
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.data, {'detail': 'Invalid snapshot provider response'})
            self.assertIn('snapshot contract mismatch', logs.output[0])
            self.assertNotIn('on_hand', logs.output[0])
        for field in ('historical_daily_demand', 'scheduled_horizon', 'as_of', 'on_hand'):
            provider.return_value = replace(grant, snapshot=replace(grant.snapshot, **{field: object()}))
            self.assertEqual(self.call().status_code, 422)
        provider.side_effect = RuntimeError('private')
        with self.assertLogs(self.module.__name__, 'ERROR') as logs:
            result = self.call()
        self.assertIsNone(logs.records[0].exc_info)
        self.assertNotIn('private', logs.output[0])
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('private', str(result.data))
