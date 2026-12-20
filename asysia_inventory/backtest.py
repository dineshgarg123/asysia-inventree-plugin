"""Offline rolling-origin comparison of conventional and empirical safety stock.

This module reads no network, database or ERP state. Demand is supplied by the
caller, and every origin sees only observations strictly before that date.
It is not an implementation of Garg's Principle.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite, sqrt
from random import Random
from statistics import mean
from typing import Sequence

from .inventree_adapter import PartSnapshot
from .predictive import EmpiricalSafetyStockEngine, SafetyStockEngine

ASSUMPTIONS = (
    'Each origin uses only demand observed strictly before its evaluation date.',
    'Both methods receive the same history, lead time, service level and no receipts.',
    'Lead-time forecasts add each buffer to the same observed mean demand.',
    'No replenishment occurs during evaluation; unmet demand is lost and balances are floored at zero.',
    'Cycle service attainment is the share of origins without a stockout; fill rate uses demand units.',
    'Only origins with an available predictive buffer are summarized, so both methods use the same origins.',
)


@dataclass(frozen=True)
class BacktestPeriod:
    """One rolling origin and its out-of-sample evaluation."""
    origin: date
    history_start: date
    as_of: date
    evaluation_start: date
    evaluation_end: date
    history_days: int
    realized_demand: tuple[float, ...]
    actual_lead_time_demand: float
    expected_lead_time_demand: float
    baseline_safety_stock: int
    predictive_safety_stock: int | None
    baseline_forecast: float
    predictive_forecast: float | None
    baseline_stockout: bool
    predictive_stockout: bool | None
    baseline_average_inventory: float
    predictive_average_inventory: float | None
    baseline_fill_rate: float
    predictive_fill_rate: float | None
    baseline_shortfall: float
    predictive_shortfall: float | None
    confidence: str
    indicators: tuple[str, ...]


@dataclass(frozen=True)
class BacktestSummary:
    """Metrics over origins where both methods have a defined buffer."""
    part_id: int
    service_level: float
    lead_time_days: int
    history_days: int
    total_origins: int
    comparable_origins: int
    insufficient_history_origins: int
    baseline_average_safety_stock: float | None
    predictive_average_safety_stock: float | None
    baseline_mean_absolute_error: float | None
    predictive_mean_absolute_error: float | None
    baseline_mean_error: float | None
    predictive_mean_error: float | None
    baseline_root_mean_square_error: float | None
    predictive_root_mean_square_error: float | None
    baseline_stockout_rate: float | None
    predictive_stockout_rate: float | None
    baseline_service_level_attainment: float | None
    predictive_service_level_attainment: float | None
    baseline_fill_rate: float | None
    predictive_fill_rate: float | None
    baseline_average_inventory_exposure: float | None
    predictive_average_inventory_exposure: float | None
    assumptions: tuple[str, ...] = ASSUMPTIONS


@dataclass(frozen=True)
class BacktestResult:
    periods: tuple[BacktestPeriod, ...]
    summary: BacktestSummary


@dataclass(frozen=True)
class SyntheticDataset:
    """Deterministic, locally generated demand and its provenance."""
    name: str
    start: date
    demand: tuple[float, ...]
    seed: int
    assumptions: tuple[str, ...]


DATASET_KINDS = ('steady', 'intermittent', 'clustered', 'spiky', 'zero')


def _quantity(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _average(values):
    return mean(values) if values else None


def _simulate(on_hand, demands):
    balance = float(on_hand)
    served_total = 0.0
    total_demand = 0.0
    shortfall = 0.0
    exposures = []
    stockout = False
    for demand in demands:
        available = max(balance, 0.0)
        served = min(available, demand)
        balance = available - served
        missed = demand - served
        total_demand += demand
        served_total += served
        shortfall += missed
        if missed > 0:
            stockout = True
        exposures.append(balance)
    fill_rate = 1.0 if total_demand == 0 else served_total / total_demand
    return stockout, mean(exposures), fill_rate, shortfall


def _validate(demand, start, lead, history_days, service_level, part_id, engine):
    if not isinstance(demand, (tuple, list)) or not demand or not all(map(_quantity, demand)):
        raise ValueError('Demand must be a finite nonnegative sequence')
    values = tuple(float(value) for value in demand)
    if type(start) is not date:
        raise ValueError('A demand start date is required')
    if type(lead) is not int or lead <= 0:
        raise ValueError('Lead time must be a positive integer')
    if type(history_days) is not int or history_days <= 0:
        raise ValueError('History window must be a positive integer')
    if type(service_level) not in (int, float) or not isfinite(service_level):
        raise ValueError('Service level must be a finite number')
    if not 0.5 <= service_level < 1:
        raise ValueError('Cycle service level must be in [0.5, 1)')
    if type(part_id) is not int or part_id <= 0:
        raise ValueError('Expected a positive part ID')
    if engine is None:
        engine = EmpiricalSafetyStockEngine()
    elif not callable(getattr(engine, 'predict', None)):
        raise ValueError('Expected a safety stock engine with predict()')
    try:
        start + timedelta(days=len(values) - 1)
    except OverflowError:
        raise ValueError('Demand dates exceed the supported range') from None
    return values, engine


def _safety_stock(prediction, expected, as_of, part_id, lead, history_days, level):
    if (prediction.part_id != part_id or prediction.as_of != as_of
            or prediction.service_level != level or prediction.lead_time_days != lead
            or prediction.history_days != history_days):
        raise ValueError('Engine did not honor the backtest inputs')
    if type(prediction.baseline_safety_stock) is not int or prediction.baseline_safety_stock < 0:
        raise ValueError('Engine returned an invalid baseline buffer')
    stock = prediction.predictive_safety_stock
    if stock is not None and (type(stock) is not int or stock < 0):
        raise ValueError('Engine returned an invalid predictive buffer')
    if not _quantity(prediction.expected_lead_time_demand):
        raise ValueError('Engine returned an invalid lead-time expectation')
    if not isfinite(expected):
        raise ValueError('Lead-time forecast exceeds the supported range')
    return stock


def _rms(errors):
    if not errors:
        return None
    scale = max(map(abs, errors))
    if not scale:
        return 0.0
    return scale * sqrt(mean((e / scale) ** 2 for e in errors))


def _summarize(periods, total_origins, part_id, level, lead, history_days):
    comparable = tuple(p for p in periods if p.predictive_safety_stock is not None)
    baseline_errors = tuple(p.baseline_forecast - p.actual_lead_time_demand for p in comparable)
    predictive_errors = tuple(
        p.predictive_forecast - p.actual_lead_time_demand for p in comparable
        if p.predictive_forecast is not None)
    baseline_stockouts = sum(p.baseline_stockout for p in comparable)
    predictive_stockouts = sum(bool(p.predictive_stockout) for p in comparable)
    count = len(comparable)
    return BacktestSummary(
        part_id=part_id, service_level=level, lead_time_days=lead, history_days=history_days,
        total_origins=total_origins, comparable_origins=count,
        insufficient_history_origins=total_origins - count,
        baseline_average_safety_stock=_average([p.baseline_safety_stock for p in comparable]),
        predictive_average_safety_stock=_average(
            [p.predictive_safety_stock for p in comparable]),
        baseline_mean_absolute_error=_average([abs(e) for e in baseline_errors]),
        predictive_mean_absolute_error=_average([abs(e) for e in predictive_errors]),
        baseline_mean_error=_average(baseline_errors),
        predictive_mean_error=_average(predictive_errors),
        baseline_root_mean_square_error=_rms(baseline_errors),
        predictive_root_mean_square_error=_rms(predictive_errors),
        baseline_stockout_rate=(baseline_stockouts / count if count else None),
        predictive_stockout_rate=(predictive_stockouts / count if count else None),
        baseline_service_level_attainment=(1 - baseline_stockouts / count if count else None),
        predictive_service_level_attainment=(1 - predictive_stockouts / count if count else None),
        baseline_fill_rate=_average([p.baseline_fill_rate for p in comparable]),
        predictive_fill_rate=_average([p.predictive_fill_rate for p in comparable]),
        baseline_average_inventory_exposure=_average(
            [p.baseline_average_inventory for p in comparable]),
        predictive_average_inventory_exposure=_average(
            [p.predictive_average_inventory for p in comparable
             if p.predictive_average_inventory is not None]),
    )


def run_backtest(*, demand: Sequence[float], start: date, lead_time_days: int,
                 history_days: int, service_level: float = 0.95,
                 part_id: int = 1, engine: SafetyStockEngine | None = None) -> BacktestResult:
    """Compare both methods over every origin with history and a full outcome window."""
    values, engine = _validate(demand, start, lead_time_days, history_days,
                               service_level, part_id, engine)
    origin_count = max(0, len(values) - history_days - lead_time_days + 1)
    periods = []
    for offset in range(history_days, history_days + origin_count):
        as_of = start + timedelta(days=offset - 1)
        history = values[offset - history_days:offset]
        realized = values[offset:offset + lead_time_days]
        snapshot = PartSnapshot(part_id=part_id, as_of=as_of, on_hand=0.0,
                                historical_daily_demand=history,
                                scheduled_horizon=(), lead_time_days=lead_time_days)
        try:
            prediction = engine.predict(snapshot, service_level=service_level)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f'Backtest prediction failed at {as_of}: {exc}') from exc
        expected = float(prediction.expected_lead_time_demand)
        stock = _safety_stock(prediction, expected, as_of, part_id,
                              lead_time_days, history_days, service_level)
        actual = sum(realized)
        if not isfinite(actual):
            raise ValueError('Realized demand exceeds the supported range')
        baseline_forecast = expected + prediction.baseline_safety_stock
        predictive_forecast = None if stock is None else expected + stock
        baseline = _simulate(baseline_forecast, realized)
        predictive = None if stock is None else _simulate(predictive_forecast, realized)
        periods.append(BacktestPeriod(
            origin=as_of + timedelta(days=1), history_start=start + timedelta(days=offset - history_days),
            as_of=as_of, evaluation_start=as_of + timedelta(days=1),
            evaluation_end=as_of + timedelta(days=lead_time_days),
            history_days=history_days, realized_demand=realized,
            actual_lead_time_demand=actual, expected_lead_time_demand=expected,
            baseline_safety_stock=prediction.baseline_safety_stock,
            predictive_safety_stock=stock, baseline_forecast=baseline_forecast,
            predictive_forecast=predictive_forecast, baseline_stockout=baseline[0],
            predictive_stockout=None if predictive is None else predictive[0],
            baseline_average_inventory=baseline[1],
            predictive_average_inventory=None if predictive is None else predictive[1],
            baseline_fill_rate=baseline[2],
            predictive_fill_rate=None if predictive is None else predictive[2],
            baseline_shortfall=baseline[3],
            predictive_shortfall=None if predictive is None else predictive[3],
            confidence=prediction.confidence, indicators=tuple(prediction.indicators),
        ))
    summary = _summarize(tuple(periods), origin_count, part_id, service_level,
                         lead_time_days, history_days)
    return BacktestResult(periods=tuple(periods), summary=summary)


def synthetic_dataset(kind: str, *, days: int, start: date = date(2025, 1, 1),
                      seed: int = 3554) -> SyntheticDataset:
    """Generate a seeded local demand series for offline regression testing."""
    if kind not in DATASET_KINDS:
        raise ValueError('Unknown synthetic dataset kind')
    if type(days) is not int or days <= 0:
        raise ValueError('Dataset length must be a positive integer')
    if type(start) is not date:
        raise ValueError('A dataset start date is required')
    if type(seed) is not int:
        raise ValueError('Seed must be an integer')
    if days - 1 > (date.max - start).days:
        raise ValueError('Dataset exceeds supported dates')
    rng = Random(seed)
    values = []
    if kind == 'zero':
        values = [0.0] * days
    elif kind == 'steady':
        values = [float(4 + rng.choice((-1, 0, 0, 1))) for _ in range(days)]
    elif kind == 'intermittent':
        values = [0.0 if rng.random() < 0.7 else float(rng.randint(1, 12))
                  for _ in range(days)]
    elif kind == 'spiky':
        values = [float(rng.randint(20, 30)) if index % 17 == 16 else float(rng.randint(1, 3))
                  for index in range(days)]
    else:
        while len(values) < days:
            amount = float(rng.randint(6, 12))
            values.extend([amount] * min(rng.randint(2, 4), days - len(values)))
            values.extend([0.0] * min(rng.randint(3, 8), days - len(values)))
    return SyntheticDataset(name=kind, start=start, demand=tuple(values), seed=seed,
                            assumptions=('Generated locally with random.Random(seed).',
                                         'No live ERP data is consulted.'))
