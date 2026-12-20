"""Read-only comparison of conventional and empirical safety stock."""
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from math import ceil
from statistics import NormalDist, pstdev
from typing import Protocol

from .baseline import InventoryPeriod, calculate_baseline
from .inventree_adapter import PartSnapshot


@dataclass(frozen=True)
class StockPrediction:
    part_id: int
    as_of: date
    method: str
    service_level: float
    lead_time_days: int
    history_days: int
    positive_demand_days: int
    daily_standard_deviation: float
    expected_lead_time_demand: float
    baseline_safety_stock: int
    predictive_safety_stock: int | None
    projected_stockout_date: date | None
    projected_balance: tuple[tuple[date, float], ...]
    confidence: str
    indicators: tuple[str, ...]
    assumptions: tuple[str, ...]
    window_count: int | None = None
    lead_time_quantile: float | None = None


class SafetyStockEngine(Protocol):
    """Strategy interface for independent, separately validated implementations."""

    def predict(self, snapshot: PartSnapshot, *, service_level: float = 0.95) -> StockPrediction:
        ...


def _validate(snapshot, service_level):
    if not isinstance(snapshot, PartSnapshot) or type(snapshot.as_of) is not date:
        raise ValueError('A dated PartSnapshot is required')
    if type(snapshot.part_id) is not int or snapshot.part_id <= 0:
        raise ValueError('Expected a positive part ID')
    if type(service_level) not in (int, float) or not 0.5 <= service_level < 1:
        raise ValueError('Cycle service level must be in [0.5, 1)')
    if type(snapshot.synthetic_lead_time) is not bool:
        raise ValueError('Invalid lead-time provenance')
    if type(snapshot.lead_time_days) is not int or snapshot.lead_time_days <= 0:
        raise ValueError('Supply a verified positive integer lead time')
    if not isinstance(snapshot.historical_daily_demand, (tuple, list)):
        raise ValueError('Expected daily demand observations')
    if not isinstance(snapshot.scheduled_horizon, (tuple, list)):
        raise ValueError('Expected a sequence of forecast periods')
    for period in snapshot.scheduled_horizon:
        if (not isinstance(period, InventoryPeriod) or type(period.day) is not date
                or period.day < snapshot.as_of):
            raise ValueError('Forecast dates must be on or after the snapshot date')


def _quantile(values, lead, level):
    """Nearest rank of contiguous sums, retaining zero days and demand clusters."""
    total = sum(values[:lead])
    windows = [total]
    for i in range(lead, len(values)):
        total += values[i] - values[i - lead]
        windows.append(total)
    rank = ceil(Fraction(str(level)) * len(windows))
    return sorted(windows)[rank - 1]


def _projection(snapshot, mean):
    # Compare exact decimal balances before rounding for display.
    balance = Fraction(str(snapshot.on_hand))
    first = None
    rows = []
    if snapshot.scheduled_horizon:
        periods = ((p.day, Fraction(str(p.demand)), Fraction(str(p.scheduled_receipts)))
                   for p in snapshot.scheduled_horizon)
    else:
        periods = ((snapshot.as_of + timedelta(days=i), mean, 0)
                   for i in range(1, snapshot.lead_time_days + 1))
    for day, demand, receipts in periods:
        balance += receipts - demand
        if first is None and balance < 0:
            first = day
        rows.append((day, round(float(balance), 6)))
    return first, tuple(rows)


class EmpiricalSafetyStockEngine:
    """Estimate a cycle-service buffer from observed lead-time demand windows."""

    def predict(self, snapshot: PartSnapshot, *, service_level: float = 0.95) -> StockPrediction:
        _validate(snapshot, service_level)
        try:
            return self._predict(snapshot, service_level)
        except OverflowError as exc:
            raise ValueError('Input exceeds supported numeric or date range') from exc

    def _predict(self, snapshot, level):
        history = snapshot.historical_daily_demand
        lead = snapshot.lead_time_days
        # The existing function also checks quantities, receipts and horizon ordering.
        baseline = calculate_baseline(
            on_hand=snapshot.on_hand, historical_daily_demand=history,
            horizon=snapshot.scheduled_horizon, lead_time_days=lead,
            service_factor=NormalDist().inv_cdf(level),
        )
        values = tuple(Fraction(str(x)) for x in history)
        n = len(values)
        mean = sum(values) / n
        expected = mean * lead
        active = sum(x > 0 for x in values)
        windows = max(0, n - lead + 1)
        cycles = n // lead
        indicators = []
        assumptions = [
            'Complete consecutive daily observations with a fixed lead time.',
            'Target is cycle service probability. Future demand resembles the observed period.',
            'Safety stock is rounded up to whole units. Overlapping windows are dependent.',
        ]
        if snapshot.synthetic_lead_time:
            assumptions.insert(0, f'Synthetic supplier lead time of {lead} days for isolated testing only. '
                                  'This value does not represent observed supplier performance.')
        if active == 0:
            indicators.append('No positive demand observed. Future demand may still occur.')
        elif active * 2 <= n:
            indicators.append('At least half the observed days have zero demand.')
        if active < 5:
            indicators.append('Fewer than five positive demand days.')
        if cycles * (1 - Fraction(str(level))) < 1:
            indicators.append('Too few non-overlapping cycles to resolve the target tail reliably.')

        quantile = stock = None
        if n < max(7, 2 * lead):
            confidence = 'insufficient'
            indicators.append('Requires at least seven days and two full lead-time cycles.')
        else:
            quantile = _quantile(values, lead, level)
            stock = max(0, ceil(quantile - expected))
            if active and quantile == 0:
                indicators.append('The selected percentile misses all observed demand spikes.')
            confidence = 'low' if indicators else 'moderate'

        if snapshot.scheduled_horizon:
            assumptions.append('Projection uses supplied periods only, with receipts before demand.')
            first, balances = _projection(snapshot, mean)
        elif stock is not None:
            assumptions.append('Projection starts tomorrow and uses mean demand for one lead time with no receipts.')
            first, balances = _projection(snapshot, mean)
        else:
            assumptions.append('No supplied horizon and insufficient data for a mean-demand projection.')
            first, balances = None, ()

        return StockPrediction(
            part_id=snapshot.part_id, as_of=snapshot.as_of, method='empirical_lead_time_quantile',
            service_level=level, lead_time_days=lead, history_days=n, positive_demand_days=active,
            daily_standard_deviation=pstdev(history), expected_lead_time_demand=float(expected),
            baseline_safety_stock=baseline.conventional_safety_stock,
            predictive_safety_stock=stock, projected_stockout_date=first,
            projected_balance=balances, confidence=confidence, indicators=tuple(indicators),
            assumptions=tuple(assumptions), window_count=windows,
            lead_time_quantile=float(quantile) if quantile is not None else None,
        )
