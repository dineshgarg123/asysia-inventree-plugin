"""Read-only InvenTree part snapshots."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from http.client import HTTPException
import json
import re
import time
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
    synthetic_lead_time: bool = False

@dataclass(frozen=True)
class AuthorizedSnapshot:
    """Trusted host attestation. None explicitly grants every location."""
    user: object
    locations: frozenset[int] | None
    snapshot: PartSnapshot


def valid_locations(locations):
    return locations is None or (
        type(locations) is frozenset and bool(locations) and all(map(_valid_id, locations)))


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


def _record_pk(row):
    if not isinstance(row, dict) or 'pk' not in row:
        raise InvenTreeError('Missing record identity')
    if not _valid_id(row['pk']):
        raise InvenTreeError('Invalid record identity')
    return row['pk']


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
        if (type(base_url) is not str or not base_url.isprintable()
                or any(c in base_url for c in (' ', '\\', '?', '#', '%'))
                or any(segment in ('.', '..') for segment in base_url.split('/'))):
            raise ValueError('Invalid installation root')
        root = urlsplit(base_url)
        if (root.port == 0 or root.scheme != 'https' or not root.hostname or root.username is not None
                or root.query or root.fragment):
            raise ValueError('Expected HTTPS installation root without credentials or query')
        if type(token) is not str or not token or not token.isascii() or not token.isprintable() or ' ' in token:
            raise ValueError('Invalid API token')
        if type(timeout) not in (int, float) or not 0 < timeout < float('inf'):
            raise ValueError('Expected positive finite timeout')
        self._url = base_url.rstrip('/') + '/api/part/'
        self._token = token
        self._timeout = timeout
        self._client = build_opener(_NoRedirect())

    def _get(self, url):
        for attempt in range(3):
            try:
                return self._request(url)
            except HTTPError as exc:
                exc.close()
                if exc.code == 429 and attempt < 2:
                    delay = (exc.headers or {}).get('Retry-After', str(2 ** attempt))
                    if isinstance(delay, str) and re.fullmatch(r'[0-5]', delay):
                        time.sleep(max(1, int(delay)))
                        continue
                error = AuthenticationError if exc.code in (401, 403) else InvenTreeError
                raise error(f'InvenTree HTTP {exc.code}') from None

    def _request(self, url):
        target = urlsplit(url)._replace(query='')
        part = urlsplit(self._url)
        if (target not in (part, urlsplit(urljoin(self._url, '../audit/')),
                           urlsplit(urljoin(self._url, '../order/so-allocation/')))
                and not (target._replace(path=part.path) == part
                         and re.fullmatch(re.escape(part.path) + r'[1-9][0-9]*/', target.path))):
            raise InvenTreeError('Unexpected read endpoint')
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
        except HTTPError:
            raise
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
        for row in self._pages(self._url, {'ordering': 'pk'}):
            yield _snapshot(row)

    def _iter_part_audit(self, part_id: int, start: date, end: date):
        """Raw parent-filtered audit pages. Dates are inclusive server dates."""
        if not _valid_id(part_id) or type(start) is not date or type(end) is not date or start > end:
            raise ValueError('Invalid audit range or part')
        endpoint = urljoin(self._url, '../audit/')
        return self._pages(endpoint, {
            'model_type': 'part.part', 'model_id': part_id, 'include_children': 'true',
            'min_date': start.isoformat(), 'max_date': end.isoformat(), 'ordering': 'pk',
        }, require_count=True)

    def _iter_sales_allocations(self, part_id: int):
        """Read exact-part allocations, including nested shipment completion dates."""
        if not _valid_id(part_id):
            raise ValueError('Invalid part ID')
        return self._pages(urljoin(self._url, '../order/so-allocation/'), {
            'part': part_id, 'include_variants': 'false', 'assigned_to_shipment': 'true',
            'shipment_detail': 'true', 'ordering': 'pk',
        }, require_count=True)

    def _pages(self, endpoint, filters, *, require_count=False):
        offset = 0
        total = None
        last_pk = 0
        for _ in range(1000):
            query = dict(limit='100', offset=str(offset), **filters)
            url = f'{endpoint}?{urlencode(query)}'
            page = self._get(url)
            if isinstance(page, list) and not require_count and offset == 0 and len(page) < 100:
                rows, following = page, None
            elif isinstance(page, dict) and 'next' in page:
                rows, following = page.get('results'), page['next']
                count = page.get('count')
                if (type(count) is not int or count < 0
                        or (total is not None and total != count)):
                    raise InvenTreeError('Missing or inconsistent pagination count')
                total = count
            else:
                raise InvenTreeError('Invalid page')
            if not isinstance(rows, list) or len(rows) > 100:
                raise InvenTreeError('Invalid results')
            for row in rows:
                pk = _record_pk(row)
                if pk == last_pk:
                    raise InvenTreeError('Pagination returned a duplicate identity')
                if pk < last_pk:
                    raise InvenTreeError('Pagination returned an unordered identity')
                last_pk = pk
            offset += len(rows)
            if total is not None and (offset > total or (following is None) != (offset == total)):
                raise InvenTreeError('Incomplete pagination')
            if following is not None:
                if not rows or not isinstance(following, str):
                    raise InvenTreeError('Invalid next page')
                try:
                    link = urlsplit(urljoin(url, following))
                    params = parse_qs(link.query, max_num_fields=20, keep_blank_values=True,
                                      strict_parsing=True)
                except ValueError:
                    raise InvenTreeError('Malformed pagination URL') from None
                query['offset'] = str(offset)
                if (link._replace(query='') != urlsplit(endpoint)
                        or params != {k: [str(v)] for k, v in query.items()}):
                    raise InvenTreeError('Unexpected pagination URL or filters')
            yield from rows
            if following is None:
                return
        raise InvenTreeError('Page limit exceeded')
