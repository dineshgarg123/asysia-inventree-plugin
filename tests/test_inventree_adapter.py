import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from asysia_inventory.inventree_adapter import (
    AuthenticationError, InvenTreeError, InvenTreeRESTSource,
)

ROOT = 'https://inventory.example/site'
PARTS = ROOT + '/api/part/'
ROW = {'pk': 4, 'in_stock': '2.5', 'total_in_stock': 19, 'on_order': 7}


def response(data):
    reply = MagicMock(status=200)
    reply.__enter__.return_value = reply
    reply.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
    return reply


class RestTests(unittest.TestCase):
    def setUp(self):
        self.source = InvenTreeRESTSource(ROOT, 'secret', timeout=3)
        self.open = self.enter_open_patch()

    def enter_open_patch(self):
        transport = patch.object(self.source._client, 'open')
        self.addCleanup(transport.stop)
        return transport.start()

    def test_detail_and_unknown_inputs(self):
        self.open.return_value = response(ROW)
        snapshot = self.source.get_part_snapshot(4)
        self.assertEqual(snapshot.on_hand, 2.5)
        self.assertEqual(snapshot.historical_daily_demand, ())
        self.assertEqual(snapshot.scheduled_horizon, ())
        self.assertIsNone(snapshot.lead_time_days)
        self.assertEqual(self.open.call_args.args[0].full_url, PARTS + '4/')

    def test_pages_authenticated_get_only(self):
        self.open.side_effect = [
            response({'results': [ROW], 'next': PARTS + '?limit=100&offset=1'}),
            response({'results': [{'pk': 5, 'in_stock': 0}], 'next': None}),
        ]
        rows = list(self.source.iter_part_snapshots())
        self.assertEqual([(r.part_id, r.on_hand) for r in rows], [(4, 2.5), (5, 0)])
        for offset, call in enumerate(self.open.call_args_list):
            request = call.args[0]
            self.assertIn(f'offset={offset}', request.full_url)
            self.assertEqual(request.get_method(), 'GET')
            self.assertIsNone(request.data)
            self.assertEqual(request.get_header('Authorization'), 'Token secret')
            self.assertEqual(call.kwargs, {'timeout': 3})

    def test_unpaginated(self):
        self.open.return_value = response([ROW])
        self.assertEqual(next(self.source.iter_part_snapshots()).part_id, 4)

    def test_http_errors(self):
        for code in (401, 403, 404, 429, 500):
            with self.subTest(code=code):
                self.open.side_effect = HTTPError(PARTS, code, 'secret', {}, None)
                expected = AuthenticationError if code in (401, 403) else InvenTreeError
                with self.assertRaises(expected) as caught:
                    self.source.get_part_snapshot(4)
                self.assertIs(type(caught.exception), expected)
                self.assertNotIn('secret', str(caught.exception))

    def test_transport(self):
        for exc in (TimeoutError(), URLError('offline')):
            self.open.side_effect = exc
            with self.assertRaises(InvenTreeError):
                self.source.get_part_snapshot(4)

    def test_invalid_stock(self):
        for value in (None, True, -1, 'NaN', 'inf', 'unknown', []):
            with self.subTest(value=value), self.assertRaises(InvenTreeError):
                self.open.return_value = response(dict(ROW, in_stock=value))
                self.source.get_part_snapshot(4)

    def test_missing_and_malformed_detail(self):
        for row in (b'{', b'\xff', [], None, {'pk': 4}, {'in_stock': 1}, dict(ROW, pk=7)):
            with self.subTest(row=row), self.assertRaises(InvenTreeError):
                self.open.return_value = response(row)
                self.source.get_part_snapshot(4)

    def test_bad_pages_stop_before_second_request(self):
        for page in ({'count': 2, 'results': [ROW], 'next': None}, {}, {'results': []}, {'results': {}, 'next': None},
                     {'results': [ROW, ROW], 'next': None},
                     {'results': [ROW], 'next': '?offset=0'},
                     {'results': [ROW], 'next': 'https://other.example/?offset=1'}):
            with self.subTest(page=page):
                self.open.reset_mock()
                self.open.return_value = response(page)
                with self.assertRaises(InvenTreeError):
                    list(self.source.iter_part_snapshots())
                self.open.assert_called_once()

    def test_invalid_configuration_and_ids(self):
        for root, token, timeout in [('http://example.org', 'key', 1), (ROOT, '', 1),
                                     (ROOT, 'key', 0), (ROOT, 'key', float('nan'))]:
            with self.assertRaises(ValueError):
                InvenTreeRESTSource(root, token, timeout=timeout)
        for part_id in (0, True, '1'):
            with self.assertRaises(ValueError):
                self.source.get_part_snapshot(part_id)
        self.open.assert_not_called()
