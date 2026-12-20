"""Optional host-only scaffold. Requires InvenTree, Django and DRF."""
from dataclasses import asdict

from django.conf import settings
from django.urls import path
from plugin import InvenTreePlugin
from plugin.mixins import UrlsMixin
from rest_framework.response import Response
from rest_framework.views import APIView

from asysia_inventory.history import HistoryUnavailable
from asysia_inventory.inventree_adapter import AuthenticationError, InvenTreeError
from asysia_inventory.predictive import EmpiricalSafetyStockEngine


class Prediction(APIView):
    # Inherit host authentication, role permissions and OAuth scope checks.
    role_required = "stock.view"
    http_method_names = ['get']
    projection_only = False
    _engine = EmpiricalSafetyStockEngine()

    def get_queryset(self):
        # InvenTree 1.7 ModelPermission inspects the model even for GET.
        from stock.models import StockItem

        return StockItem.objects.none()

    def _snapshot(self, request, part_id):
        provider = getattr(settings, 'ASYSIA_AUTHORIZED_SNAPSHOT', None)
        if not callable(provider):
            return None, Response({'detail': 'Snapshot provider unavailable'}, status=503)
        try:
            snapshot = provider(request.user, part_id)
        except PermissionError:
            return None, Response(status=404)
        except HistoryUnavailable:
            return None, Response({'detail': 'Demand history unavailable'}, status=422)
        except AuthenticationError:
            return None, Response({'detail': 'Inventory source authentication failed'}, status=503)
        except InvenTreeError:
            return None, Response({'detail': 'Inventory source unavailable'}, status=503)
        except (ValueError, OverflowError):
            return None, Response({'detail': 'Invalid planning inputs'}, status=422)
        if snapshot is None or snapshot.part_id != part_id:
            return None, Response(status=404)
        if not snapshot.historical_daily_demand or snapshot.lead_time_days is None:
            return None, Response({'detail': 'Demand history and lead time required'}, status=422)
        if self.projection_only and not snapshot.scheduled_horizon:
            return None, Response({'detail': 'Forecast horizon required'}, status=422)
        return snapshot, None

    def get(self, request, part_id):
        # The host must enforce user, part and stock scope before returning data.
        snapshot, error = self._snapshot(request, part_id)
        if error is not None:
            return error
        try:
            prediction = self._engine.predict(snapshot)
        except (ValueError, OverflowError):
            return Response({'detail': 'Invalid planning inputs'}, status=422)
        if prediction.predictive_safety_stock is None:
            return Response({
                'detail': 'Insufficient demand history',
                'part_id': part_id,
                'as_of': snapshot.as_of,
                'on_hand': snapshot.on_hand,
                'lead_time_days': snapshot.lead_time_days,
                'history_days': prediction.history_days,
                'indicators': list(prediction.indicators),
                'assumptions': list(prediction.assumptions),
            }, status=422, headers={'Cache-Control': 'private, no-store'})
        data = asdict(prediction)
        data['on_hand'] = snapshot.on_hand
        data['first_stockout_date'] = data['projected_stockout_date']
        data['historical_daily_demand'] = list(snapshot.historical_daily_demand)
        if self.projection_only:
            data = {
                'part_id': data['part_id'],
                'as_of': data['as_of'],
                'on_hand': data['on_hand'],
                'lead_time_days': data['lead_time_days'],
                'history_days': data['history_days'],
                'projected_balance': data['projected_balance'],
                'first_stockout_date': data['first_stockout_date'],
                'assumptions': data['assumptions'],
            }
        return Response(data, headers={'Cache-Control': 'private, no-store'})


class AsysiaPlugin(UrlsMixin, InvenTreePlugin):
    NAME = 'ASYSIA Inventory'
    SLUG = 'asysia-inventory'
    URLS = [
        path('parts/<int:part_id>/prediction/', Prediction.as_view(), name='prediction'),
        path('parts/<int:part_id>/projection/', Prediction.as_view(projection_only=True),
             name='projection'),
    ]
