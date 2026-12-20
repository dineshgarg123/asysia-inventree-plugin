"""Offline only. No host imports, database connections or subprocess calls."""
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from integration_test import demand_fixture as fixture
from integration_test import run_demand
from asysia_inventory.inventree_adapter import InvenTreeRESTSource


class FixtureTests(unittest.TestCase):
    def test_equivalent_database_addresses(self):
        for server in ('172.22.0.2', '172.22.0.2/32'):
            with self.subTest(server=server):
                fixture.guard_address(server, '172.22.0.2')

    def test_database_address_mismatch(self):
        for server in ('172.22.0.3', '172.22.0.3/32', '172.22.0.2/24'):
            with self.subTest(server=server), self.assertRaisesRegex(RuntimeError, 'address mismatch'):
                fixture.guard_address(server, '172.22.0.2')

    def test_invalid_database_addresses_fail_closed(self):
        for server, docker in ((None, '172.22.0.2'), ('bad', 'bad'), ('172.22.0.2/32', '')):
            with self.subTest(server=server, docker=docker), self.assertRaises(RuntimeError):
                fixture.guard_address(server, docker)

    def test_isolation(self):
        settings = dict(NAME='asysia_test', USER='asysia_test', HOST='db', PORT='5432')
        args = [fixture.PROJECT, 'postgresql', settings, 'asysia_test', 'asysia_test']
        fixture.guard(*args)
        for i in (0, 1, 3, 4):
            wrong = args.copy()
            wrong[i] = 'other'
            with self.assertRaises(RuntimeError):
                fixture.guard(*wrong)
        for key in settings:
            with self.assertRaises(RuntimeError):
                fixture.guard(*args[:2], {**settings, key: 'other'}, *args[3:])

    def test_no_creation_in_verify_and_no_duplicate_on_rerun(self):
        marker = SimpleNamespace(IPN=fixture.IPN, name=fixture.MARK)
        create, validate = Mock(return_value=marker), Mock()
        with self.assertRaises(RuntimeError):
            fixture.ensure(None, 'verify', create, validate)
        create.assert_not_called()
        part = fixture.ensure(None, 'apply-336', create, validate)
        for mode in ('apply-336', 'verify'):
            self.assertIs(fixture.ensure(part, mode, create, validate), marker)
        create.assert_called_once_with()
        self.assertEqual(validate.call_count, 3)

    def test_collision_and_drift_do_not_reseed(self):
        create = Mock()
        part = SimpleNamespace(IPN=fixture.IPN, name='other')
        with self.assertRaises(RuntimeError):
            fixture.ensure(part, 'apply-336', create, Mock())
        part.name = fixture.MARK
        with self.assertRaises(RuntimeError):
            fixture.ensure(part, 'apply-336', create, Mock(side_effect=RuntimeError))
        create.assert_not_called()

    def test_offline_movement_ledger(self):
        self.assertEqual(fixture.SHIPMENTS, ((2, 15), (1, 10)))
        self.assertEqual(100 + 50 - 20 - 15 - 10 - 5, 100)
        self.assertEqual(100 + 50 - 15 - 10 - 5, 120)
        events = []
        for pk, (code, amount) in enumerate(((1, 100), (70, 50), (20, 20),
                                             (60, 15), (60, 10), (12, 5)), 1):
            events.append(dict(pk=pk, model_type='stock.stockitem', object_pk=str(pk),
                               parent_model_type='part.part', parent_object_pk='7',
                               timestamp='2025-03-30T12:00:00Z', event_type=code,
                               action=0 if code in (1, 70) else 1,
                               changes={'location': [9, 10 if code == 20 else None]},
                               deltas={'quantity': amount, 'salesorder': {'pk': 36}}))
        allocations = [dict(pk=i, part=7, item=i, order=36, shipment=i, quantity=qty,
                            shipment_detail=dict(pk=i, order=36, shipment_date=day))
                       for i, qty, day in [(4, 15, '2025-03-29'), (5, 10, '2025-03-30')]]
        client = InvenTreeRESTSource('https://fixture.example', 'dummy')

        def get(url):
            route = urlsplit(url)
            offset = int(parse_qs(route.query)['offset'][0])
            rows = events if route.path == '/api/audit/' else allocations
            following = None
            if offset + 1 < len(rows):
                following = '?' + route.query.replace(f'offset={offset}', f'offset={offset + 1}')
            return dict(results=[rows[offset]], next=following, count=len(rows))

        client._get = Mock(side_effect=get)
        result = fixture.check_series(client, 7, date(2025, 3, 31), 9, 10, 5)
        self.assertEqual(sum(result), 25)
        self.assertEqual(client._get.call_count, 32)

        # The live path uses normal pages and reuses the initial evidence scan.
        admin = object()
        def dispatch(path, user):
            self.assertIs(user, admin)
            route = urlsplit(path)
            self.assertEqual(parse_qs(route.query)['limit'], ['100'])
            rows = events if route.path == '/api/audit/' else allocations
            return SimpleNamespace(status_code=200,
                                   data=dict(results=rows, next=None, count=len(rows)))

        reads = fixture.FixtureReads(dispatch)
        normalize = Mock(side_effect=lambda page: page)
        cached = fixture.fixture_client(reads, admin, normalize)
        list(cached._iter_part_audit(7, date(2025, 2, 27), date(2025, 4, 1)))
        self.assertEqual(fixture.check_series(cached, 7, date(2025, 3, 31), 9, 10, 5), result)
        self.assertEqual(reads.calls, {'/api/audit/': 1, '/api/order/so-allocation/': 1})
        normalize.assert_called_once()

    def test_runner_payload_compiles_without_execution(self):
        code = run_demand.payload('verify', '192.0.2.1')
        compile(code, 'fixture336', 'exec')
        self.assertIn('from fixture336.history import', code)
        self.assertNotIn('from asysia_inventory.', code)

    @patch('integration_test.run_demand.subprocess.check_output')
    def test_container_selection_fails_closed(self, output):
        for result in ('', 'first\nsecond\n'):
            output.return_value = result
            with self.assertRaises(RuntimeError):
                run_demand.running('web')

    def test_population_uses_official_workflows(self):
        import sys
        from unittest.mock import call

        company, orders, stock, parts, tasks = [Mock() for _ in range(5)]
        for model in (company.Company, orders.PurchaseOrder, orders.SalesOrder, stock.StockLocation):
            model.objects.filter.return_value.exists.return_value = False
        part = parts.Part.objects.create.return_value
        part.creation_date = date(2025, 3, 31)
        part.get_stock_count.return_value = 150
        admin = SimpleNamespace(pk=72)
        main, second = Mock(), Mock()
        stock.StockLocation.objects.create.side_effect = [main, second]
        opening = stock.StockItem.objects.create.return_value
        lots = [Mock(pk=i, quantity=q) for i, q in enumerate((20, 15, 10), 1)]
        opening.splitStock.side_effect = lots
        shipments = [Mock(pk=i) for i in (101, 102)]
        orders.SalesOrderShipment.objects.create.side_effect = shipments
        with patch.dict(sys.modules, {'company.models': company, 'order.models': orders,
                                     'order.tasks': tasks, 'stock.models': stock,
                                     'part.models': parts}):
            self.assertIs(fixture.populate(admin), part)
        stock.StockItem.objects.create.assert_called_once_with(part=part, location=main, quantity=100)
        purchase = orders.PurchaseOrder.objects.create.return_value
        purchase.place_order.assert_called_once_with()
        purchase.receive_line_item.assert_called_once_with(
            orders.PurchaseOrderLineItem.objects.create.return_value, main, 50, admin)
        lots[0].move.assert_called_once_with(second, fixture.MARK, admin)
        orders.SalesOrder.objects.create.return_value.issue_order.assert_called_once_with()
        self.assertEqual([x.kwargs['quantity'] for x in
                          orders.SalesOrderAllocation.objects.create.call_args_list], [15, 10])
        for shipment in shipments:
            shipment.check_can_complete.assert_called_once_with()
        self.assertEqual(tasks.complete_sales_order_shipment.call_args_list,
                         [call(101, 72, '2025-03-29'), call(102, 72, '2025-03-30')])
        opening.take_stock.assert_called_once_with(5, admin, notes=fixture.MARK)
