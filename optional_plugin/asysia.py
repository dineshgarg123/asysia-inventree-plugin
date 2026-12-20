"""Optional host-only scaffold. Requires InvenTree, Django and DRF."""
from dataclasses import asdict

from django.conf import settings
from django.urls import path
from plugin import InvenTreePlugin
from plugin.mixins import UrlsMixin
from rest_framework.response import Response
from rest_framework.views import APIView

from asysia_inventory import calculate_baseline


class Prediction(APIView):
    # Inherit host authentication, role permissions and OAuth scope checks.
    role_required = "stock.view"
    http_method_names = ['get']
    projection_only = False

    def get_queryset(self):
        # InvenTree 1.7 ModelPermission inspects the model even for GET.
        from stock.models import StockItem

        return StockItem.objects.none()

    def get(self, request, part_id):
        # The host must enforce user, part and stock scope before returning data.
        provider = getattr(settings, 'ASYSIA_AUTHORIZED_SNAPSHOT', None)
        if not callable(provider):
            return Response({'detail': 'Snapshot provider unavailable'}, status=503)
        snapshot = provider(request.user, part_id)
        if snapshot is None or snapshot.part_id != part_id:
            return Response(status=404)
        if not snapshot.historical_daily_demand or snapshot.lead_time_days is None:
            return Response({'detail': 'Demand history and lead time required'}, status=422)
        if self.projection_only and not snapshot.scheduled_horizon:
            return Response({'detail': 'Forecast horizon required'}, status=422)
        try:
            result = calculate_baseline(
                on_hand=snapshot.on_hand,
                historical_daily_demand=snapshot.historical_daily_demand,
                horizon=snapshot.scheduled_horizon,
                lead_time_days=snapshot.lead_time_days,
            )
        except (ValueError, OverflowError):
            return Response({'detail': 'Invalid planning inputs'}, status=422)
        data = asdict(result)
        if self.projection_only:
            data = {key: data[key] for key in ('projected_balance', 'first_stockout_date')}
        return Response({'part_id': part_id, 'as_of': snapshot.as_of, **data},
                        headers={'Cache-Control': 'private, no-store'})


class AsysiaPlugin(UrlsMixin, InvenTreePlugin):
    NAME = 'ASYSIA Inventory'
    SLUG = 'asysia-inventory'
    URLS = [
        path('parts/<int:part_id>/prediction/', Prediction.as_view(), name='prediction'),
        path('parts/<int:part_id>/projection/', Prediction.as_view(projection_only=True),
             name='projection'),
    ]
