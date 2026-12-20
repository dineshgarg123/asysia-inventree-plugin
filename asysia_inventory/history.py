"""Read-only, complete-day gross demand from InvenTree 1.7.7 allocations and stock events."""
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Callable
from zoneinfo import ZoneInfo

from .inventree_adapter import InvenTreeError, InvenTreeRESTSource, PartSnapshot, _valid_id, valid_locations


class HistoryUnavailable(InvenTreeError):
    """No trustworthy demand series can be returned."""


@dataclass(frozen=True)
class HistoryScope:
    """Trusted provider assertion for one user, part, timezone and snapshot.

    Coverage ends at the exclusive snapshot date. None means ALL locations.
    """
    snapshot: PartSnapshot
    complete_from: date
    locations: frozenset[int] | None
    voided_events: frozenset[int] = frozenset()


# StockHistoryCode values in 1.7.7. None denotes a generic audit change.
CATEGORIES = {
    'shipment': {60, 100},
    'manufacturing': {30, 57},
    'return': {15, 31, 36, 80, 105},
    'transfer': {20},
    'receipt': {70},
    'adjustment': {5, 6, 10, 11, 12, 13, 25},
    'related': {None, 1, 35, 40, 42, 45, 46, 47, 48, 50, 55, 56},
}


def _id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 20:
        value = int(value)
    if not _valid_id(value):
        raise HistoryUnavailable('Missing or invalid audit reference')
    return value


def _instant(value):
    if not isinstance(value, str):
        raise HistoryUnavailable('Missing audit timestamp')
    try:
        stamp = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise HistoryUnavailable('Invalid or naive audit timestamp') from None


def _quantity(value):
    if type(value) not in (int, float, str):
        raise HistoryUnavailable('Missing demand quantity')
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise HistoryUnavailable('Malformed demand quantity') from None
    if not amount.is_finite() or amount <= 0 or not 0 < float(amount) < float('inf'):
        raise HistoryUnavailable('Invalid outbound quantity')
    return amount


def _in_scope(row, locations):
    if locations is None:
        return True
    changes = row.get('changes')
    location = changes.get('location') if isinstance(changes, dict) else None
    if not isinstance(location, list) or len(location) != 2:
        raise HistoryUnavailable('Unverified source location')
    return _id(location[0]) in locations


def _reference(value):
    return _id(value.get('pk') if isinstance(value, dict) else value)


def _completed_allocations(rows, part_id):
    """Match the post-split stock item and order. The audit has no shipment PK."""
    completed = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise HistoryUnavailable('Malformed allocation')
        pk = _id(row.get('pk'))
        if pk in seen or _id(row.get('part')) != part_id:
            raise HistoryUnavailable('Repeated or unrelated sales allocation')
        seen.add(pk)
        if 'shipment' in row and row['shipment'] is None:
            continue
        detail = row.get('shipment_detail')
        order = _id(row.get('order'))
        if (not isinstance(detail, dict) or 'shipment_date' not in detail
                or _id(detail.get('pk')) != _id(row.get('shipment'))
                or _id(detail.get('order')) != order):
            raise HistoryUnavailable('Unverified shipment linkage')
        if detail['shipment_date'] is None:
            continue
        try:
            day = date.fromisoformat(detail['shipment_date'])
        except (ValueError, TypeError):
            raise HistoryUnavailable('Invalid shipment date') from None
        key = (_id(row.get('item')), order)
        if key in completed:
            raise HistoryUnavailable('Ambiguous shipment allocation')
        completed[key] = (day, _quantity(row.get('quantity')))
    return completed


def _check_dispatch(row, changes):
    action = row.get('action')
    if type(action) is not int or action not in (0, 1):
        raise HistoryUnavailable('Invalid consumption action')
    if 'location' in changes:
        location = changes['location']
        if (not isinstance(location, list) or len(location) != 2
                or location[1] not in (None, 'None')):
            raise HistoryUnavailable('Outbound stock still assigned to a location')


class HistoricalDemandSource:
    """InventoryReadSource decorator with authorization before any audit request."""

    def __init__(self, client: InvenTreeRESTSource,
                 authorize: Callable[[int], HistoryScope | None], *,
                 days=90, mode='shipment', zone='UTC'):
        if type(days) is not int or days not in (30, 90, 180):
            raise ValueError('Expected 30, 90 or 180 days')
        if mode not in ('shipment', 'manufacturing'):
            raise ValueError('Unknown demand mode')
        self.client = client
        self.authorize = authorize
        self.days = days
        self.mode = mode
        self.zone = ZoneInfo(zone)

    def get_part_snapshot(self, part_id: int) -> PartSnapshot:
        if not _valid_id(part_id):
            raise ValueError('Invalid part ID')
        scope = self.authorize(part_id)
        if (type(scope) is not HistoryScope or type(scope.snapshot) is not PartSnapshot
                or not _valid_id(scope.snapshot.part_id)
                or scope.snapshot.part_id != part_id):
            raise PermissionError('Unauthorized part')
        if not valid_locations(scope.locations):
            raise PermissionError('Invalid location grant')
        if not isinstance(scope.voided_events, frozenset) or not all(map(_valid_id, scope.voided_events)):
            raise HistoryUnavailable('Invalid void references')
        end = scope.snapshot.as_of
        if type(end) is not date or end > datetime.now(self.zone).date():
            raise HistoryUnavailable('Invalid local snapshot date')
        if (end - date.min).days < self.days + 2:
            raise HistoryUnavailable('Audit range precedes supported dates')
        start = end - timedelta(days=self.days)
        if type(scope.complete_from) is not date or scope.complete_from > start:
            raise HistoryUnavailable('Incomplete audit coverage')
        # Server date filtering can use a different calendar zone from the business.
        rows = self.client._iter_part_audit(part_id, start - timedelta(days=2),
                                           end + timedelta(days=1))
        events = {}
        for row in rows:
            if not isinstance(row, dict):
                raise HistoryUnavailable('Malformed audit row')
            model = row.get('model_type')
            if model == 'part.part' and _id(row.get('object_pk')) == part_id:
                continue
            if (row.get('parent_model_type') != 'part.part'
                    or _id(row.get('parent_object_pk')) != part_id):
                raise HistoryUnavailable('Unverified part linkage')
            if model != 'stock.stockitem':
                if not isinstance(model, str) or '.' not in model:
                    raise HistoryUnavailable('Missing audit model')
                continue
            pk = _id(row.get('pk'))
            stamp = _instant(row.get('timestamp'))
            try:
                local_day = stamp.astimezone(self.zone).date()
            except OverflowError:
                raise HistoryUnavailable('Invalid local audit date') from None
            # Keep padded order events for comparison with the business date.
            if not start <= local_day < end and not (
                    self.mode == 'shipment' and row.get('event_type') == 60):
                continue
            if pk in events:
                if events[pk][1] != row:
                    raise HistoryUnavailable('Conflicting audit identity')
                continue
            events[pk] = (stamp, row, local_day)
        if not events:
            raise HistoryUnavailable('No stock history in window')
        completed = {}
        if self.mode == 'shipment':
            completed = _completed_allocations(self.client._iter_sales_allocations(part_id), part_id)
        evidence = False
        totals = [Decimal(0)] * self.days
        outstanding = set()
        for pk in sorted(events, key=lambda key: (events[key][0], key)):
            _, row, day = events[pk]
            item = _id(row.get('object_pk'))
            code = row.get('event_type', 'missing')
            if (code is not None and type(code) is not int) or not any(
                    code in group for group in CATEGORIES.values()):
                raise HistoryUnavailable('Unclassified or legacy stock event')
            allocation = None
            if code == 60 and self.mode == 'shipment':
                deltas = row.get('deltas')
                if not isinstance(deltas, dict):
                    raise HistoryUnavailable('Missing sales order reference')
                key = (item, _reference(deltas.get('salesorder')))
                allocation = completed.pop(key, None)
                if allocation is None:
                    if pk in scope.voided_events or not start <= day < end:
                        continue
                    raise HistoryUnavailable('No matching completed shipment')
                day, _ = allocation
                if not start <= day < end:
                    continue
            evidence = True
            if code is None:
                changes = row.get('changes')
                if not isinstance(changes, dict) or any(
                        field in changes for field in ('customer', 'sales_order', 'consumed_by')):
                    raise HistoryUnavailable('Unclassified outbound field change')
            if code in (15, 31, 80, 105) and pk not in scope.voided_events:
                outstanding.discard(item)
            if code not in CATEGORIES[self.mode] or pk in scope.voided_events:
                continue
            deltas = row.get('deltas')
            changes = row.get('changes')
            if deltas is None and isinstance(changes, dict):
                deltas = {}
            if not isinstance(deltas, dict) or not isinstance(changes, dict):
                raise HistoryUnavailable('Missing event data')
            _check_dispatch(row, changes)
            if code == 30 and 'buildorder' not in deltas:
                if 'consumed_by' in changes:
                    raise HistoryUnavailable('Unverified build installation')
                continue  # Manual installation, not build consumption.
            if not _in_scope(row, scope.locations):
                continue
            if code in (30, 57):
                build = _reference(deltas.get('buildorder'))
                if 'consumed_by' in changes:
                    link = changes['consumed_by']
                    if not isinstance(link, list) or len(link) != 2 or _id(link[1]) != build:
                        raise HistoryUnavailable('Conflicting build consumption')
            if code == 100 and row['action'] != 1:
                raise HistoryUnavailable('Direct customer dispatch requires an update')
            if code == 100 and 'customer' in deltas:
                customer = deltas['customer']
                _reference(customer)
            elif code == 100:
                customer = changes.get('customer')
                if not isinstance(customer, list) or len(customer) != 2:
                    raise HistoryUnavailable('Unverified direct customer shipment')
                _id(customer[1])
            quantity = deltas.get('quantity')
            if ('quantity' not in deltas and type(row.get('action')) is int
                    and row['action'] == 0):
                # A bulk split CREATE stores the shipped amount as the new field.
                pair = changes.get('quantity')
                if isinstance(pair, list) and len(pair) == 2 and pair[0] in (None, 'None'):
                    quantity = pair[1]
            if item in outstanding:
                raise HistoryUnavailable('Repeated outbound item without a return')
            outstanding.add(item)
            amount = _quantity(quantity)
            if allocation is not None:
                if amount != allocation[1]:
                    raise HistoryUnavailable('Shipment quantity disagrees with stock event')
            totals[(day - start).days] += amount
        if any(start <= day < end for day, _ in completed.values()):
            raise HistoryUnavailable('Completed shipment missing stock evidence')
        if not evidence:
            raise HistoryUnavailable('No stock history in window')
        values = tuple(map(float, totals))
        if not all(map(isfinite, values)):
            raise HistoryUnavailable('Demand overflow')
        return replace(scope.snapshot, historical_daily_demand=values)
