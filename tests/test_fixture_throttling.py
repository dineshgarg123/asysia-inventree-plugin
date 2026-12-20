"""Offline DRF-style responses for the fixture's GET-only retry policy."""
from datetime import date
from unittest import TestCase
from unittest.mock import Mock, call, patch

from integration_test.demand_fixture import FixtureReads, fixture_client


def response(status, retry=None, data=None):
    result = Mock(status_code=status, data=data)
    result.get.return_value = retry
    return result


class FixtureThrottleTests(TestCase):
    def setUp(self):
        self.dispatch = Mock()
        self.reads = FixtureReads(self.dispatch)
        self.admin = object()
        self.path = '/api/audit/?limit=100&offset=0'
        for target in ('integration_test.demand_fixture.time.sleep', 'builtins.print'):
            patcher = patch(target)
            mock = patcher.start()
            self.addCleanup(patcher.stop)
            if target.endswith('sleep'):
                self.sleep = mock

    def test_retry_after_seconds_same_request_and_identity(self):
        ok = response(200)
        limited = response(429, '2')
        self.dispatch.side_effect = [limited, ok]
        self.assertIs(self.reads.get(self.path, self.admin), ok)
        limited.get.assert_called_once_with('Retry-After')
        self.sleep.assert_called_once_with(2)
        self.assertEqual(self.dispatch.call_args_list, [call(self.path, self.admin)] * 2)

    @patch('integration_test.demand_fixture.time.time', return_value=0.25)
    def test_retry_after_http_date_rounds_up(self, clock):
        self.dispatch.side_effect = [response(429, 'Thu, 01 Jan 1970 00:00:03 GMT'), response(200)]
        self.reads.get(self.path, self.admin)
        self.sleep.assert_called_once_with(3)

    def test_missing_and_malformed_use_bounded_backoff(self):
        self.dispatch.side_effect = [response(429), response(429, 'invalid'), response(200)]
        self.reads.get(self.path, self.admin)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])

    def test_persistent_rate_limit_stops_after_two_retries(self):
        self.dispatch.return_value = response(429, '1')
        with self.assertRaisesRegex(RuntimeError, '429 after 3 attempts'):
            self.reads.get(self.path, self.admin)
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_long_delay_fails_without_retrying_early(self):
        self.dispatch.return_value = response(429, '60')
        with self.assertRaisesRegex(RuntimeError, 'Retry-After'):
            self.reads.get(self.path, self.admin)
        self.dispatch.assert_called_once()
        self.sleep.assert_not_called()

    def test_budget_is_shared_across_calls(self):
        self.dispatch.side_effect = [response(429, '4'), response(200), response(429, '2')]
        self.reads.get(self.path, self.admin)
        with self.assertRaisesRegex(RuntimeError, 'budget exhausted'):
            self.reads.get('/api/order/so-allocation/', self.admin)
        self.sleep.assert_called_once_with(4)

    def test_no_retry_for_access_denied_or_other_errors(self):
        for status in (401, 403, 404, 500):
            self.dispatch.return_value = response(status)
            self.assertEqual(self.reads.get(self.path, None).status_code, status)
        self.assertEqual(self.dispatch.call_count, 4)
        self.sleep.assert_not_called()

    def test_cache_scoped_to_one_run_and_separate_from_permissions(self):
        ok = response(200, data=dict(results=[], count=0, next=None))
        self.dispatch.side_effect = [response(429, '1'), ok, response(403), ok]
        for _ in range(2):
            client = fixture_client(self.reads, self.admin, lambda page: page)
            for _ in range(2):
                self.assertEqual(list(client._iter_sales_allocations(7)), [])
            if self.dispatch.call_count == 2:
                path = self.dispatch.call_args.args[0]
                self.assertEqual(self.reads.get(path, None).status_code, 403)
        self.assertEqual(self.dispatch.call_count, 4)

    def test_rate_limit_on_second_page_retries_only_that_page(self):
        first = response(200, data=dict(count=2, results=[{'pk': 1}], next=(
            '?limit=100&offset=1&model_type=part.part&model_id=7&include_children=true'
            '&min_date=2025-01-01&max_date=2025-01-02&ordering=pk')))
        last = response(200, data=dict(count=2, results=[{'pk': 2}], next=None))
        self.dispatch.side_effect = [first, response(429, '1'), last]
        client = fixture_client(self.reads, self.admin, lambda page: page)
        for _ in range(2):
            rows = list(client._iter_part_audit(7, date(2025, 1, 1), date(2025, 1, 2)))
            self.assertEqual(rows, [{'pk': 1}, {'pk': 2}])
        requests = self.dispatch.call_args_list
        self.assertEqual(len(requests), 3)
        self.assertIn('offset=1', requests[1].args[0])
        self.assertEqual(requests[1], requests[2])
