"""Integration image only. Never enable this synthetic scenario in production."""
from datetime import timedelta

from InvenTree.wsgi import application
from django.conf import settings
from django.utils.timezone import localdate
from part.models import Part

from asysia_inventory import InventoryPeriod
from asysia_inventory.inventree_adapter import AuthorizedSnapshot, PartSnapshot


def scenario(user, part_id):
    if not (user.is_active and user.is_superuser and user.username == 'asysia_admin'):
        return None
    part = Part.objects.filter(pk=part_id, IPN='ASY-315-C').first()
    if part is None:
        return None
    today = localdate()
    # Synthetic observations, lead time and receipt scenario, independent of draft PO.
    horizon = tuple(InventoryPeriod(today + timedelta(days=i), 5, receipt)
                    for i, receipt in enumerate((0, 0, 20), 1))
    snapshot = PartSnapshot(part.pk, today, float(part.get_stock_count(include_variants=False)),
                            (5,) * 7, horizon, 2)
    return AuthorizedSnapshot(user, None, snapshot)


settings.ASYSIA_AUTHORIZED_SNAPSHOT = scenario
