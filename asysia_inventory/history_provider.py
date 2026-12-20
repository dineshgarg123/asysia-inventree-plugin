"""Trusted host-side wiring from authorized history grants to plugin snapshots."""
from asysia_inventory.history import HistoricalDemandSource, HistoryScope
from asysia_inventory.inventree_adapter import (
    AuthorizedSnapshot, PartSnapshot, _valid_id, valid_locations,
)


def authorized_snapshot_provider(*, grant, client, days=30, mode='shipment', zone='UTC'):
    """Build the read-only ASYSIA_AUTHORIZED_SNAPSHOT callable for one host."""
    if not callable(grant):
        raise ValueError('Expected an authorization callable')
    if type(days) is not int or days not in (30, 90, 180):
        raise ValueError('Expected 30, 90 or 180 days')
    if mode not in ('shipment', 'manufacturing'):
        raise ValueError('Unknown demand mode')
    if not callable(client) or hasattr(client, '_iter_part_audit'):
        raise ValueError('Expected a user-bound read client factory')

    def provider(user, part_id):
        if (getattr(user, 'is_authenticated', False) is not True
                or getattr(user, 'is_active', False) is not True or not _valid_id(part_id)):
            return None
        scope = grant(user, part_id)
        if scope is None:
            return None
        if (type(scope) is not HistoryScope or not valid_locations(scope.locations)
                or type(scope.snapshot) is not PartSnapshot or not _valid_id(scope.snapshot.part_id)
                or scope.snapshot.part_id != part_id):
            return None
        if scope.snapshot.historical_daily_demand != ():
            raise ValueError('History grant must not preseed demand')
        if not _valid_id(scope.snapshot.lead_time_days):
            raise ValueError('Verified lead time required')
        read = client(user)
        source = HistoricalDemandSource(
            read, lambda pk: scope if pk == part_id else None,
            days=days, mode=mode, zone=zone,
        )
        return AuthorizedSnapshot(user, scope.locations, source.get_part_snapshot(part_id))

    return provider
