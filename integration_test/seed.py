"""Run once via manage.py shell on the disposable test database only."""
import os
from datetime import timedelta
from importlib.metadata import entry_points

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.utils.timezone import localdate

from build.models import Build
from common.models import InvenTreeSetting
from company.models import Company, SupplierPart
from order.models import PurchaseOrder, PurchaseOrderLineItem
from part.models import BomItem, Part
from plugin.models import PluginConfig
from stock.models import StockItem, StockLocation

if connection.settings_dict['NAME'] != 'asysia_test' or connection.settings_dict['HOST'] != 'db':
    raise RuntimeError('Unexpected database')
entry = entry_points(group='inventree_plugins', name='asysia_inventory')['asysia_inventory']
slug = entry.load().SLUG
print('Plugin entry point:', slug)
User = get_user_model()
with transaction.atomic():
    if Part.objects.exists():
        raise RuntimeError('Requires an empty part catalog. No changes made.')
    admin = User.objects.filter(username='asysia_admin').first()
    if admin is None:
        admin = User.objects.create_superuser(
            'asysia_admin', 'admin@example.test', os.environ['INVENTREE_ADMIN_PASSWORD'])
    if not admin.is_superuser:
        raise RuntimeError('Unexpected admin account')
    User.objects.create_user(username='asysia_denied', password=None)
    location = StockLocation.objects.create(name='ASYSIA bench')
    component = Part.objects.create(name='Test resistor', IPN='ASY-315-C',
                                    component=True, purchaseable=True)
    assembly = Part.objects.create(name='Test board', IPN='ASY-315-A', assembly=True)
    StockItem.objects.create(part=component, location=location, quantity=8)
    supplier = Company.objects.create(name='Fixture supplier', is_supplier=True)
    sku = SupplierPart.objects.create(part=component, supplier=supplier, SKU='TEST-20')
    order = PurchaseOrder.objects.create(reference='PO-0315', supplier=supplier)
    PurchaseOrderLineItem.objects.create(order=order, part=sku, quantity=20,
                                         target_date=localdate() + timedelta(days=3))
    BomItem.objects.create(part=assembly, sub_part=component, quantity=2)
    Build.objects.create(reference='BO-0315', title='Fixture build', part=assembly,
                         quantity=3, destination=location)

InvenTreeSetting.set_setting('ENABLE_PLUGINS_URL', True, change_user=admin)
config, _ = PluginConfig.objects.get_or_create(key=slug)
config.activate(True)
print('Enabled', slug, 'component pk', component.pk, 'assembly pk', assembly.pk)
