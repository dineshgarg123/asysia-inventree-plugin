"""Auditable conventional baseline for testing InvenTree integration.

This is NOT an implementation of the Garg's Principle patent claims.
It does not change inventory or create orders.
"""
from dataclasses import dataclass
from datetime import date
from math import ceil, isfinite, sqrt
from statistics import mean, pstdev
from typing import Sequence

@dataclass(frozen=True)
class InventoryPeriod:
    day: date
    demand: float
    scheduled_receipts: float = 0.0

@dataclass(frozen=True)
class InventoryResult:
    average_daily_demand: float
    conventional_safety_stock: int
    reorder_point: int
    projected_balance: tuple[tuple[date, float], ...]
    first_stockout_date: date | None
    reorder_suggested: bool
    suggested_order_qty: int


def _quantity(value):
    try:
        return type(value) in (int, float) and isfinite(value) and value >= 0
    except OverflowError:
        return False


def calculate_baseline(*, on_hand: float, historical_daily_demand: Sequence[float],
                       horizon: Sequence[InventoryPeriod], lead_time_days: int,
                       service_factor: float = 1.65, minimum_order_qty: int = 0) -> InventoryResult:
    """Conventional normal-demand baseline: SS=z*stdev(daily demand)*sqrt(lead time).

    Units are assumed discrete; supplier lead-time variation is not modeled.
    Forecast dates must be sorted and unique. Forecast scenarios here use
    per-period demand supplied by the caller, not an inferred patented model.
    """
    for values in (historical_daily_demand, horizon):
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
            raise ValueError('Demand and horizon must be sequences')
    historical_daily_demand = tuple(historical_daily_demand)
    horizon = tuple(horizon)
    if not historical_daily_demand:
        raise ValueError('At least one historical daily demand observation is required')
    if not all(_quantity(v) for v in historical_daily_demand):
        raise ValueError('Historical demand must be finite and nonnegative')
    vals = [float(v) for v in historical_daily_demand]
    if not _quantity(on_hand):
        raise ValueError('On-hand stock must be finite and nonnegative')
    if type(lead_time_days) is not int or lead_time_days <= 0:
        raise ValueError('Lead time must be a positive integer')
    if not _quantity(service_factor):
        raise ValueError('Service factor must be finite and nonnegative')
    if type(minimum_order_qty) is not int or minimum_order_qty < 0:
        raise ValueError('Minimum order quantity must be a nonnegative integer')
    prev = None
    for p in horizon:
        if (type(p) is not InventoryPeriod or type(p.day) is not date
                or (prev is not None and p.day <= prev)):
            raise ValueError('Horizon dates must be strictly increasing')
        prev = p.day
        if not _quantity(p.demand) or not _quantity(p.scheduled_receipts):
            raise ValueError('Demand and receipts must be finite and nonnegative')
    avg = mean(vals)
    sigma = pstdev(vals) if len(vals) > 1 else 0.0
    try:
        ss = ceil(service_factor * sigma * sqrt(lead_time_days) - 1e-12)
        reorder_point = ceil(avg * lead_time_days + ss - 1e-12)
    except OverflowError:
        raise ValueError('Safety stock or reorder point exceeds numerical range') from None
    balance = float(on_hand)
    projection = []
    first = None
    for p in horizon:
        balance += p.scheduled_receipts - p.demand
        if not isfinite(balance):
            raise ValueError('Projected stock exceeds numerical range')
        projection.append((p.day, round(balance, 6)))
        if balance < 0 and first is None:
            first = p.day
    # Read-only suggestion, not an order. Ignore future receipts here to avoid
    # assuming that all future supply arrives before the reorder date.
    suggested = max(0, reorder_point - on_hand)
    qty = max(minimum_order_qty, ceil(suggested)) if suggested > 0 else 0
    return InventoryResult(
        average_daily_demand=avg,
        conventional_safety_stock=ss,
        reorder_point=reorder_point,
        projected_balance=tuple(projection),
        first_stockout_date=first,
        reorder_suggested=qty > 0,
        suggested_order_qty=qty,
    )
