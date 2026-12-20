"""Read-only InvenTree part snapshots."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from http.client import HTTPException
import json
from math import isfinite
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from typing import Protocol, Sequence
from .baseline import InventoryPeriod

@dataclass(frozen=True)
class PartSnapshot:
    part_id: int
    as_of: date
    on_hand: float
    historical_daily_demand: tuple[float, ...]
    scheduled_horizon: tuple[InventoryPeriod, ...]
    lead_time_days: int | None

class InventoryReadSource(Protocol):
    def get_part_snapshot(self, part_id: int) -> PartSnapshot: ...

class StaticSnapshotSource:
    """Test fixture source only: proves callers can use a read-only adapter."""
    def __init__(self, snapshots: Sequence[PartSnapshot]):
        self._snapshots = {s.part_id: s for s in snapshots}

    def get_part_snapshot(self, part_id: int) -> PartSnapshot:
        return self._snapshots[part_id]


class InvenTreeError(Exception):
    """Request failed or the server returned unusable inventory."""


class AuthenticationError(InvenTreeError):
    """Token rejected or access denied."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _valid_id(value):
    return type(value) is int and value > 0


def _snapshot(row, expected_id=None):
    if not isinstance(row, dict) or not _valid_id(row.get('pk')):
        raise InvenTreeError('Missing or invalid part ID')
    if expected_id is not None and row['pk'] != expected_id:
        raise InvenTreeError('Unexpected part ID')
    value = row.get('in_stock')
    if type(value) not in (int, float, str):
        raise InvenTreeError('Missing or invalid in_stock')
    try:
        quantity = float(value)
    except (ValueError, OverflowError):
        raise InvenTreeError('Invalid in_stock') from None
    if not isfinite(quantity) or quantity < 0:
        raise InvenTreeError('Invalid in_stock')
    return PartSnapshot(row['pk'], datetime.now(timezone.utc).date(), quantity, (), (), None)


class InvenTreeRESTSource:
    """Read part and audit endpoints from an HTTPS installation root."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 10):
        root = urlsplit(base_url)
        if (root.scheme != 'https' or not root.hostname or root.username is not None
                or root.query or root.fragment):
            raise ValueError('Expected HTTPS installation root without credentials or query')
        if not token or not token.isascii() or not token.isprintable() or ' ' in token:
            raise ValueError('Invalid API token')
        if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
            raise ValueError('Expected positive finite timeout')
        self._url = base_url.rstrip('/') + '/api/part/'
        self._token = token
        self._timeout = timeout
        self._client = build_opener(_NoRedirect())

    def _get(self, url):
        request = Request(url, headers={'Authorization': 'Token ' + self._token,
                                        'Accept': 'application/json'}, method='GET')
        try:
            with self._client.open(request, timeout=self._timeout) as response:
                if response.status != 200:
                    raise InvenTreeError(f'Unexpected HTTP {response.status}')
                body = response.read(8_388_609)
                if len(body) > 8_388_608:
                    raise InvenTreeError('Response exceeds 8 MiB')
                return json.loads(body)
        except HTTPError as exc:
            exc.close()
            error = AuthenticationError if exc.code in (401, 403) else InvenTreeError
            raise error(f'InvenTree HTTP {exc.code}') from None
        except (OSError, HTTPException):
            raise InvenTreeError('InvenTree connection failed or timed out') from None
        except (ValueError, RecursionError):
            raise InvenTreeError('Malformed JSON response') from None

    def get_part_snapshot(self, part_id: int) -> PartSnapshot:
        if not _valid_id(part_id):
            raise ValueError('Expected positive integer part ID')
        return _snapshot(self._get(f'{self._url}{part_id}/'), part_id)

    def iter_part_snapshots(self):
        """Stream limit/offset pages. Rebuild URLs locally to protect the token."""
        seen = set()
        for row in self._pages(self._url, {'ordering': 'pk'}):
            snapshot = _snapshot(row)
            if snapshot.part_id in seen:
                raise InvenTreeError('Repeated part')
            seen.add(snapshot.part_id)
            yield snapshot

    def _iter_part_audit(self, part_id: int, start: date, end: date):
        """Raw parent-filtered audit pages. Dates are inclusive server dates."""
        if not _valid_id(part_id) or type(start) is not date or type(end) is not date or start > end:
            raise ValueError('Invalid audit range or part')
        endpoint = urljoin(self._url, '../audit/')
        return self._pages(endpoint, {
            'model_type': 'part.part', 'model_id': part_id, 'include_children': 'true',
            'min_date': start.isoformat(), 'max_date': end.isoformat(), 'ordering': 'timestamp',
        }, require_count=True)

    def _iter_sales_allocations(self, part_id: int):
        """Read exact-part allocations, including nested shipment completion dates."""
        if not _valid_id(part_id):
            raise ValueError('Invalid part ID')
        return self._pages(urljoin(self._url, '../order/so-allocation/'), {
            'part': part_id, 'include_variants': 'false', 'assigned_to_shipment': 'true',
            'shipment_detail': 'true', 'ordering': 'shipment_date',
        }, require_count=True)

    def _pages(self, endpoint, filters, *, require_count=False):
        offset = 0
        total = None
        previous_ids = set()
        for _ in range(1000):
            url = f'{endpoint}?limit=100&offset={offset}&{urlencode(filters)}'
            page = self._get(url)
            if require_count and (not isinstance(page, dict) or 'count' not in page):
                raise InvenTreeError('Missing pagination count')
            if isinstance(page, list) and offset == 0:
                rows, following = page, None
            elif isinstance(page, dict) and 'next' in page:
                rows, following = page.get('results'), page['next']
            else:
                raise InvenTreeError('Invalid page')
            if not isinstance(rows, list):
                raise InvenTreeError('Invalid results')
            if isinstance(page, dict) and 'count' in page:
                count = page['count']
                if total is not None and total != count:
                    raise InvenTreeError('Pagination count changed')
                total = count
                end = offset + len(rows)
                if (type(count) is not int or count < end
                        or (following is None) != (count == end)):
                    raise InvenTreeError('Inconsistent pagination count')
            if require_count:
                # An overlapping offset page can displace an unseen event even
                # when the count stays stable. Never publish that partial scan.
                current_ids = set()
                for row in rows:
                    if not isinstance(row, dict) or not _valid_id(row.get('pk')):
                        raise InvenTreeError('Missing record identity')
                    if row['pk'] in previous_ids:
                        raise InvenTreeError('Overlapping result pages')
                    current_ids.add(row['pk'])
                previous_ids.update(current_ids)
            yield from rows
            if following is None:
                return
            offset += len(rows)
            if not rows or not isinstance(following, str):
                raise InvenTreeError('Invalid next page')
            try:
                link = urlsplit(urljoin(url, following))
                params = parse_qs(link.query, max_num_fields=20)
            except ValueError:
                raise InvenTreeError('Malformed pagination URL') from None
            if (link._replace(query='') != urlsplit(endpoint)
                    or params.get('offset') != [str(offset)]):
                raise InvenTreeError('Unexpected pagination URL or offset')
        raise InvenTreeError('Page limit exceeded')
