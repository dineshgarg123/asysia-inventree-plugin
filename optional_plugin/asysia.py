"""Read-only InvenTree plugin using host authentication and permissions."""
from dataclasses import asdict
import logging

from django.conf import settings
from django.urls import path
from plugin import InvenTreePlugin
from plugin.mixins import UrlsMixin
from rest_framework.response import Response
from rest_framework.views import APIView

from asysia_inventory.history import HistoryUnavailable
from asysia_inventory.inventree_adapter import (
    AuthenticationError, AuthorizedSnapshot, InvenTreeError, PartSnapshot,
    _valid_id, valid_locations,
)
from asysia_inventory.predictive import EmpiricalSafetyStockEngine


logger = logging.getLogger(__name__)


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
        user = getattr(request, 'user', None)
        if (getattr(user, 'is_authenticated', False) is not True
                or getattr(user, 'is_active', False) is not True or not _valid_id(part_id)):
            return None, Response(status=404)
        provider = getattr(settings, 'ASYSIA_AUTHORIZED_SNAPSHOT', None)
        if not callable(provider):
            logger.error('ASYSIA snapshot provider missing or not callable')
            return None, Response({'detail': 'Snapshot provider unavailable'}, status=503)
        try:
            grant = provider(user, part_id)
        except PermissionError:
            return None, Response(status=404)
        except HistoryUnavailable:
            return None, Response({'detail': 'Demand history unavailable'}, status=422)
        except AuthenticationError:
            logger.error('ASYSIA inventory source authentication failed')
            return None, Response({'detail': 'Inventory source authentication failed'}, status=503)
        except InvenTreeError:
            logger.error('ASYSIA inventory source read failed')
            return None, Response({'detail': 'Inventory source unavailable'}, status=503)
        except (ValueError, OverflowError):
            return None, Response({'detail': 'Invalid planning inputs'}, status=422)
        except Exception:
            # Keep request objects, credentials and snapshot contents out of the message.
            logger.error('ASYSIA unexpected snapshot provider failure')
            return None, Response({'detail': 'Snapshot provider unavailable'}, status=503)
        if grant is None:
            return None, Response(status=404)
        if type(grant) is not AuthorizedSnapshot or type(grant.snapshot) is not PartSnapshot:
            logger.error('ASYSIA snapshot contract mismatch: expected AuthorizedSnapshot and '
                         'PartSnapshot, got %s and %s', type(grant).__qualname__,
                         type(grant.snapshot).__qualname__ if type(grant) is AuthorizedSnapshot
                         else 'unchecked')
            return None, Response({'detail': 'Invalid snapshot provider response'}, status=503)
        snapshot = grant.snapshot
        if (grant.user is not user or not valid_locations(grant.locations)
                or not _valid_id(snapshot.part_id) or snapshot.part_id != part_id):
            return None, Response(status=404)
        if (type(snapshot.historical_daily_demand) is not tuple
                or type(snapshot.scheduled_horizon) is not tuple):
            return None, Response({'detail': 'Invalid planning inputs'}, status=422)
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
    NAME = 'ASYSIA Inventory Intelligence'
    AUTHOR = 'Dinesh Kumar Garg'
    VERSION = '0.1.0b1'
    DESCRIPTION = 'Read-only conventional and empirical safety stock and projected balances.'
    SLUG = 'asysia-inventory'
    URLS = [
        path('parts/<int:part_id>/prediction/', Prediction.as_view(), name='prediction'),
        path('parts/<int:part_id>/projection/', Prediction.as_view(projection_only=True),
             name='projection'),
    ]
