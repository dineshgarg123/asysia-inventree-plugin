"""Step 3.36. Importing this module performs no database or Docker operations."""
from dataclasses import replace
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from math import ceil
import time
from ipaddress import ip_address, ip_interface
from urllib.parse import urlsplit

PROJECT = 'asysia-inventree-test'
IPN = 'ASY-336-C'
MARK = 'ASYSIA-336-v1'
MAIN, SECOND = 'ASYSIA 336 main', 'ASYSIA 336 secondary'
PO, SO = 'PO-0336', 'SO-0336'
SHIPMENTS = ((2, 15), (1, 10))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def guard_address(server_address, docker_address):
    """PostgreSQL inet::text may include a host prefix. Require an exact IP."""
    try:
        server = ip_interface(server_address)
        expected = ip_address(docker_address)
    except ValueError as exc:
        raise RuntimeError('Invalid database address') from exc
    require(server.network.prefixlen == server.max_prefixlen and server.ip == expected,
            'Database address mismatch')


def guard(project, vendor, settings, database, user):
    require(project == PROJECT and vendor == 'postgresql'
            and settings.get('HOST') == 'db' and settings.get('PORT') in (5432, '5432')
            and settings.get('NAME') == database == 'asysia_test'
            and settings.get('USER') == user == 'asysia_test', 'Wrong database or project')


def ensure(existing, mode, create, validate):
    """Called under the fixture transaction lock. Never repair or reset a partial run."""
    require(mode in ('verify', 'apply-336'), 'Explicit mode required')
    if existing is None:
        require(mode == 'apply-336', 'Fixture absent')
        existing = create()
    require(existing.IPN == IPN and existing.name == MARK, 'Fixture identifier collision')
    validate(existing)
    return existing


def populate(admin):
    from company.models import Company, SupplierPart
    from order.models import (PurchaseOrder, PurchaseOrderLineItem, SalesOrder,
                              SalesOrderAllocation, SalesOrderLineItem, SalesOrderShipment)
    from order.tasks import complete_sales_order_shipment
    from part.models import Part
    from stock.models import StockItem, StockLocation

    require(not (StockLocation.objects.filter(name__in=[MAIN, SECOND]).exists()
                 or Company.objects.filter(name=MARK).exists()
                 or PurchaseOrder.objects.filter(reference=PO).exists()
                 or SalesOrder.objects.filter(reference=SO).exists()), 'Fixture namespace occupied')
    part = Part.objects.create(name=MARK, IPN=IPN, purchaseable=True, salable=True)
    main = StockLocation.objects.create(name=MAIN)
    second = StockLocation.objects.create(name=SECOND)
    company = Company.objects.create(name=MARK, is_supplier=True, is_customer=True)
    sku = SupplierPart.objects.create(part=part, supplier=company, SKU=IPN)
    opening = StockItem.objects.create(part=part, location=main, quantity=100)
    purchase = PurchaseOrder.objects.create(reference=PO, supplier=company)
    line = PurchaseOrderLineItem.objects.create(order=purchase, part=sku, quantity=50)
    purchase.place_order()
    purchase.receive_line_item(line, main, 50, admin)
    require(part.get_stock_count(include_variants=False) == 150, 'PO receipt failed')

    # Move a whole child so the move and both dispatches retain an old location.
    def lot(quantity):
        opening.refresh_from_db()
        child = opening.splitStock(quantity, main, admin)
        require(child and child.pk != opening.pk and child.quantity == quantity, 'Split failed')
        return child

    require(lot(20).move(second, MARK, admin), 'Move failed')
    sale = SalesOrder.objects.create(reference=SO, customer=company)
    sales_line = SalesOrderLineItem.objects.create(order=sale, part=part, quantity=25)
    sale.issue_order()
    for offset, quantity in SHIPMENTS:
        shipment = SalesOrderShipment.objects.create(order=sale, reference=f'336-{offset}')
        SalesOrderAllocation.objects.create(line=sales_line, shipment=shipment,
                                            item=lot(quantity), quantity=quantity)
        shipment.check_can_complete()
        # Run the official completion task synchronously, without queuing a second job.
        day = part.creation_date - timedelta(days=offset)
        complete_sales_order_shipment(shipment.pk, admin.pk, day.isoformat())
    opening.refresh_from_db()
    require(opening.take_stock(5, admin, notes=MARK), 'Adjustment failed')
    return part


def validate(part):
    from order.models import PurchaseOrderLineItem, SalesOrder, SalesOrderAllocation
    from stock.models import StockLocation

    receipt = PurchaseOrderLineItem.objects.get(order__reference=PO, part__part=part)
    require(receipt.quantity == receipt.received == 50, 'Receipt drift')
    sale = SalesOrder.objects.get(reference=SO, lines__part=part)
    print(f'Part {part.IPN} pk={part.pk}, sales order {sale.reference} pk={sale.pk}, '
          f'purchase order {receipt.order.reference} pk={receipt.order_id}')
    actual = list(SalesOrderAllocation.objects.filter(
        line__order__reference=SO, item__part=part).order_by('shipment__shipment_date')
        .values_list('shipment__shipment_date', 'quantity'))
    require(actual == [(part.creation_date - timedelta(days=d), q) for d, q in SHIPMENTS],
            'Shipment drift')
    for name, expected in ((MAIN, 100), (SECOND, 20)):
        location = StockLocation.objects.get(name=name)
        stock = part.stock_entries(include_variants=False, in_stock=True, location=location)
        require(sum(item.quantity for item in stock) == expected, 'Location balance drift')
    require(part.get_stock_count(include_variants=False) == 120, 'Total stock drift')


def check_series(client, part_id, anchor, main_id, second_id, void_pk):
    from asysia_inventory.history import HistoryScope, HistoricalDemandSource
    from asysia_inventory.inventree_adapter import PartSnapshot

    snapshot = PartSnapshot(part_id, anchor, 120, (), (), None)
    scope = HistoryScope(snapshot, anchor - timedelta(days=30), None)
    # This is a controlled synthetic window, never a production retention grant.
    def extract(grant):
        source = HistoricalDemandSource(client, lambda pk: grant if pk == part_id else None,
                                        days=30)
        return source.get_part_snapshot(part_id).historical_daily_demand

    expected = (0,) * 28 + (15, 10)
    require(extract(scope) == expected, 'Expected exactly 25 shipped on two dates')
    # Counterfactual cancellation only. No return or reversal is posted.
    reversed_scope = replace(scope, voided_events=frozenset({void_pk}))
    require(extract(reversed_scope) == (0,) * 28 + (15, 0), 'Void simulation failed')
    for loc, balance, values in ((main_id, 100, expected), (second_id, 20, (0,) * 30)):
        scoped = replace(scope, locations=frozenset({loc}),
                         snapshot=replace(snapshot, on_hand=balance))
        require(extract(scoped) == values, 'Location scope failed')
    try:
        extract(None)
    except PermissionError:
        pass
    else:
        raise RuntimeError('Unauthorized extraction succeeded')
    return expected


def precise_audit_page(page, part_id, lookup, render, reported):
    """Recover precision only for stock events already returned by the authorized API."""
    from asysia_inventory.inventree_adapter import _record_pk

    results = []
    for row in page['results']:
        pk = _record_pk(row)
        if row.get('model_type') == 'stock.stockitem':
            require(row.get('parent_model_type') == 'part.part'
                    and str(row.get('parent_object_pk')) == str(part_id),
                    'Unexpected audit parent')
            raw = row.get('timestamp')
            stamp = lookup(pk, row['object_pk'], part_id)
            require(isinstance(stamp, datetime) and stamp.utcoffset() is not None
                    and isinstance(raw, str) and render(stamp) == raw,
                    f'Unverified audit timestamp pk={pk} api={raw!r}')
            if reported is not None and pk not in reported:
                print(f'Audit pk={pk} event={row.get("event_type")} api={raw!r} '
                      f'stored={stamp.isoformat()}')
                reported.add(pk)
            row = dict(row, timestamp=stamp.isoformat())
        results.append(row)
    return dict(page, results=results)


def _retry_delay(header, attempt):
    """Respect server delays. Use short backoff for missing or unusable hints."""
    value = (header or '').strip()
    if value.isascii() and value.isdecimal():
        # Reject unreasonably large numbers without converting arbitrary input.
        return int(value) if len(value) <= 9 else float('inf')
    if value:
        try:
            until = parsedate_to_datetime(value)
            if until.tzinfo is not None:
                return max(0, ceil(until.timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return 2 ** attempt


class FixtureReads:
    """GET-only retry policy for one fixture transaction, including permission probes."""

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.remaining = 5
        self.calls = {}

    def get(self, path, user):
        endpoint = urlsplit(path).path
        for attempt in range(3):
            self.calls[endpoint] = self.calls.get(endpoint, 0) + 1
            response = self.dispatch(path, user)
            if response.status_code != 429:
                return response
            header = response.get('Retry-After')
            delay = _retry_delay(header, attempt)
            if attempt == 2 or delay > self.remaining:
                raise RuntimeError(f'GET {endpoint} HTTP 429 after {attempt + 1} attempts, '
                                   f'Retry-After={header!r}, retry budget exhausted')
            self.remaining -= delay
            print(f'GET {endpoint} HTTP 429, retrying in {delay}s')
            time.sleep(delay)


def fixture_client(reads, admin, normalize):
    """One admin, one part and one verification run. Never cache permission probes."""
    from asysia_inventory.inventree_adapter import InvenTreeRESTSource

    pages = {}

    class LocalReadClient(InvenTreeRESTSource):
        def _get(self, url):
            parts = urlsplit(url)
            require(parts.path in ('/api/audit/', '/api/order/so-allocation/'), 'Unexpected route')
            if url not in pages:
                response = reads.get(parts.path + '?' + parts.query, admin)
                require(response.status_code == 200, f'GET {parts.path} failed: {response.status_code}')
                pages[url] = normalize(response.data) if parts.path == '/api/audit/' else response.data
            return pages[url]

    return LocalReadClient('https://127.0.0.1:18419', 'unused')


def _ordered_fixture_view(callback):
    """Keep the resolved DRF list view and force a total order before SQL slicing."""
    class OrderedFixtureList(callback.cls):
        def paginate_queryset(self, queryset):
            # The host may ignore ordering=pk. Use the already filtered queryset,
            # retaining permissions, part/date filters, annotations and serializer.
            return super().paginate_queryset(queryset.order_by('pk'))

    options = dict(callback.initkwargs)
    args = (dict(callback.actions),) if hasattr(callback, 'actions') else ()
    ordered = OrderedFixtureList.as_view(*args, **options)
    # A URL-level decorator may enforce additional access checks. Never replace
    # a resolved callback if as_view() did not reproduce its wrapper chain.
    original, candidate = callback, ordered
    while original is not None and candidate is not None:
        require(original.__code__ is candidate.__code__, 'Unexpected fixture route wrapper')
        original = getattr(original, '__wrapped__', None)
        candidate = getattr(candidate, '__wrapped__', None)
    require(original is candidate, 'Unexpected fixture route wrapper')
    return ordered


def api_reads(part_id, admin, *, report=False):
    """One local GET client bound to the calling fixture identity and part."""

    from audit.models import AuditLogEntry
    from audit.serializers import AuditLogEntrySerializer
    from django.urls import resolve
    from rest_framework.test import APIRequestFactory, force_authenticate
    factory = APIRequestFactory()
    timestamp_field = AuditLogEntrySerializer().fields['timestamp']
    reported = set() if report else None

    def lookup(pk, item_id, part_id):
        return AuditLogEntry.objects.values_list('timestamp', flat=True).get(
            pk=pk, content_type__app_label='stock', content_type__model='stockitem',
            object_pk=str(item_id), parent_content_type__app_label='part',
            parent_content_type__model='part', parent_object_pk=str(part_id))

    def get(path, user):
        request = factory.get(path, secure=True, HTTP_HOST='127.0.0.1:18419')
        if user is not None:
            force_authenticate(request, user=user)
        endpoint = urlsplit(path).path
        require(endpoint in ('/api/audit/', '/api/order/so-allocation/'), 'Unexpected route')
        match = resolve(endpoint)
        view = _ordered_fixture_view(match.func)
        return view(request, *match.args, **match.kwargs)

    reads = FixtureReads(get)
    client = fixture_client(reads, admin, lambda page: precise_audit_page(
        page, part_id, lookup, timestamp_field.to_representation, reported))
    return reads, client


def verify_api(part, admin, denied):
    from rest_framework.settings import api_settings
    from stock.models import StockLocation

    print("Configured API throttle rates", api_settings.DEFAULT_THROTTLE_RATES)
    reads, client = api_reads(part.pk, admin, report=True)
    for path in (f'/api/order/so-allocation/?part={part.pk}&limit=100',
                 f'/api/audit/?model_type=part.part&model_id={part.pk}&include_children=true&limit=100'):
        for user in (None, denied):
            response = reads.get(path, user)
            require(response.status_code in (401, 403) or
                    (user is not None and response.status_code == 200
                     and response.data.get('count') == 0 and response.data.get('results') == []),
                    'Unexpected fixture access')
    anchor = part.creation_date
    rows = list(client._iter_part_audit(part.pk, anchor - timedelta(days=32),
                                        anchor + timedelta(days=1)))
    codes = [row['event_type'] for row in rows if row['model_type'] == 'stock.stockitem']
    require(codes.count(60) == 2 and {1, 70, 20, 12} <= set(codes), 'Incomplete movement evidence')
    from order.models import SalesOrderAllocation
    last_item = SalesOrderAllocation.objects.get(line__order__reference=SO, quantity=10).item_id
    void_pk, = [r['pk'] for r in rows if r['model_type'] == 'stock.stockitem'
                and r['event_type'] == 60 and int(r['object_pk']) == last_item]
    check_series(client, part.pk, anchor, StockLocation.objects.get(name=MAIN).pk,
                 StockLocation.objects.get(name=SECOND).pk, void_pk)
    print('Verified gross 25, locations 100 + 20, adjustment -5, API calls including permission probes and retries', reads.calls)


def run(project, mode, db_address):
    from django.contrib.auth import get_user_model
    from django.db import connection, transaction
    from part.models import Part

    with transaction.atomic():
        with connection.cursor() as cursor:
            if mode == 'verify':
                cursor.execute('SET TRANSACTION READ ONLY')
            cursor.execute('SELECT inet_server_addr()::text')
            guard_address(cursor.fetchone()[0], db_address)
            cursor.execute('SELECT current_database(), current_user')
            guard(project, connection.vendor, connection.settings_dict, *cursor.fetchone())
            if mode == 'apply-336':
                cursor.execute('SELECT pg_advisory_xact_lock(336, 177)')
        require(Part.objects.filter(IPN='ASY-315-C', name='Test resistor').count() == 1,
                'Isolated seed marker absent')
        users = get_user_model().objects
        admin = users.get(username='asysia_admin', is_superuser=True, is_active=True)
        denied = users.get(username='asysia_denied', is_superuser=False, is_staff=False)
        try:
            existing = Part.objects.get(IPN=IPN)
        except Part.DoesNotExist:
            existing = None
        part = ensure(existing, mode, lambda: populate(admin), validate)
        verify_api(part, admin, denied)
