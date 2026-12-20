"""Trusted host-side wiring from authorized history grants to plugin snapshots."""
from asysia_inventory.history import HistoricalDemandSource, HistoryScope
from asysia_inventory.inventree_adapter import PartSnapshot


def authorized_snapshot_provider(*, grant, client, days=30, mode='shipment', zone='UTC'):
    """Build the read-only ASYSIA_AUTHORIZED_SNAPSHOT callable for one host."""
    if not callable(grant):
        raise ValueError('Expected an authorization callable')
    if days not in (30, 90, 180):
        raise ValueError('Expected 30, 90 or 180 days')
    if mode not in ('shipment', 'manufacturing'):
        raise ValueError('Unknown demand mode')
    if not (callable(client) or hasattr(client, '_iter_part_audit')):
        raise ValueError('Expected a read client or read client factory')

    def provider(user, part_id):
        scope = grant(user, part_id)
        if scope is None:
            return None
        if (not isinstance(scope, HistoryScope)
                or not isinstance(scope.snapshot, PartSnapshot)
                or scope.snapshot.part_id != part_id):
            return None
        if scope.snapshot.historical_daily_demand:
            raise ValueError('History grant must not preseed demand')
        if scope.snapshot.lead_time_days is None:
            raise ValueError('Verified lead time required')
        read = client(user) if not hasattr(client, '_iter_part_audit') else client
        source = HistoricalDemandSource(
            read, lambda pk: scope if pk == part_id else None,
            days=days, mode=mode, zone=zone,
        )
        return source.get_part_snapshot(part_id)

    return provider
