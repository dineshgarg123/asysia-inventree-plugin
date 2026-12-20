"""Isolated test WSGI only. Never enable these grants in production."""
from dataclasses import replace
from datetime import timedelta
import os
import re
from statistics import mean

from InvenTree.wsgi import application
from django.conf import settings
from django.utils.timezone import localdate
from part.models import Part

from asysia_inventory import InventoryPeriod
from asysia_inventory.history import HistoryScope, HistoryUnavailable
from asysia_inventory.inventree_adapter import AuthorizedSnapshot, PartSnapshot, _valid_id

if __package__:
    from . import demand_fixture as fixture
    from .history_provider import authorized_snapshot_provider
else:  # Gunicorn imports fixture_wsgi from /opt/checks.
    import demand_fixture as fixture
    from history_provider import authorized_snapshot_provider


def _fixture_admin(user):
    return (getattr(user, 'is_authenticated', False) is True
            and getattr(user, 'is_active', False) is True
            and getattr(user, 'is_superuser', False) is True
            and getattr(user, 'username', None) == 'asysia_admin')


def _lead_336():
    verified = os.environ.get('ASYSIA_336_VERIFIED_LEAD_DAYS')
    synthetic = os.environ.get('ASYSIA_336_TEST_LEAD_DAYS')
    if synthetic is not None:
        if verified is not None or synthetic != '2':
            raise ValueError('Synthetic mode requires exactly two days and no verified setting')
        return 2, True
    if not verified or not re.fullmatch(r'[1-9][0-9]?', verified) or int(verified) > 15:
        raise ValueError('Verified lead must fit two cycles in 30 days')
    return int(verified), False


def _grant_336(user, part_id):
    from stock.models import StockLocation

    if not _fixture_admin(user):
        return None
    part = Part.objects.filter(pk=part_id, IPN=fixture.IPN, name=fixture.MARK).first()
    if part is None:
        return None
    lead, synthetic = _lead_336()
    locations = set()
    on_hand = 0
    for name, expected in ((fixture.MAIN, 100), (fixture.SECOND, 20)):
        location = StockLocation.objects.get(name=name)
        if not _valid_id(location.pk) or location.pk in locations:
            raise PermissionError
        locations.add(location.pk)
        entries = part.stock_entries(include_variants=False, in_stock=True, location=location)
        balance = 0
        for item in entries:
            if item.location_id != location.pk or item.part_id != part_id:
                raise PermissionError
            balance += item.quantity
        if balance != expected:
            raise HistoryUnavailable('Fixture location balance drift')
        on_hand += balance
    anchor = part.creation_date
    note = None
    if synthetic:
        note = (f'Synthetic supplier lead time of {lead} days for isolated testing only. '
                'This value does not represent observed supplier performance.')
    snapshot = PartSnapshot(part_id, anchor, float(on_hand), (), (), lead,
                            lead_time_assumption=note)
    return HistoryScope(snapshot, anchor - timedelta(days=30), frozenset(locations))


def _historical_336(user, part_id):
    from django.db import connection, transaction

    # Start a fresh read-only snapshot before looking up the historical fixture.
    project = os.environ.get('ASYSIA_FIXTURE_PROJECT')
    if (project != fixture.PROJECT
            or ('ASYSIA_336_TEST_LEAD_DAYS' in os.environ
                and os.environ.get('COMPOSE_PROJECT_NAME', project) != project)
            or connection.vendor != 'postgresql'
            or connection.in_atomic_block or not connection.get_autocommit()):
        raise PermissionError
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute('SELECT current_database(), current_user')
            fixture.guard(project, connection.vendor, connection.settings_dict, *cursor.fetchone())
        provider = authorized_snapshot_provider(
            grant=_grant_336, client=lambda caller: fixture.api_reads(part_id, caller)[1],
            days=30, mode='shipment', zone='UTC')
        grant = provider(user, part_id)
    if grant is None:
        return None
    snapshot = grant.snapshot
    history = snapshot.historical_daily_demand
    # A fixture invariant only. Never substitute expected values for source data.
    if history != (0,) * 28 + (15, 10):
        raise HistoryUnavailable('Unexpected fixture shipment history')
    daily = mean(history)
    horizon = tuple(InventoryPeriod(snapshot.as_of + timedelta(days=i), daily, 0)
                    for i in range(1, snapshot.lead_time_days + 1))
    return replace(grant, snapshot=replace(snapshot, scheduled_horizon=horizon))


def scenario(user, part_id):
    if not _fixture_admin(user) or not _valid_id(part_id):
        return None
    part = Part.objects.filter(pk=part_id, IPN='ASY-315-C').first()
    if part is None:
        return _historical_336(user, part_id)
    today = localdate()
    # Legacy ASY-315-C only. Its synthetic receipt never applies to ASY-336-C.
    horizon = tuple(InventoryPeriod(today + timedelta(days=i), 5, receipt)
                    for i, receipt in enumerate((0, 0, 20), 1))
    snapshot = PartSnapshot(part.pk, today, float(part.get_stock_count(include_variants=False)),
                            (5,) * 7, horizon, 2)
    return AuthorizedSnapshot(user, None, snapshot)


settings.ASYSIA_AUTHORIZED_SNAPSHOT = scenario
