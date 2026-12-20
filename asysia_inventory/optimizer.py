"""Optional integer safety-stock calibration over chronological backtest windows.

Candidate buffers are generated from training data, selected on validation data
and evaluated once on held-out data. This module reads no network, database or
ERP state and is not an implementation of Garg's Principle.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from math import ceil, isfinite, sqrt
from statistics import NormalDist, pstdev
from typing import Callable, Sequence

from .backtest import BacktestPeriod, BacktestResult, BacktestSummary, _summarize, run_backtest
from .baseline import calculate_baseline
from .inventree_adapter import PartSnapshot
from .predictive import EmpiricalSafetyStockEngine
from .predictive import StockPrediction

TOLERANCE = 1e-12

OPTIMIZATION_ASSUMPTIONS = (
    'Integer candidate buffers are generated only from the training prefix.',
    'The smallest candidate meeting the selected target on validation origins is chosen once.',
    'Cycle service and unit fill rate are reported separately; only the selected target controls qualification.',
    'The held-out window is evaluated once after selection and never influences candidate choice.',
    'Safety stock is not total inventory position; planned cover is observed mean demand plus buffer.',
    'No receipts, replenishment, lead-time variability, trend or seasonality are modeled.',
    'Unmet demand is lost and balances are floored at zero.',
    'Small synthetic samples give noisy attainment estimates and do not establish statistical superiority.',
)


@dataclass(frozen=True)
class CandidateEvaluation:
    """Validation outcome for one candidate buffer."""
    buffer: int
    sample_size: int
    cycle_service: float | None
    unit_fill_rate: float | None
    stockout_frequency: float | None
    average_inventory_exposure: float | None
    planned_cover_mae: float | None
    qualifies: bool


@dataclass(frozen=True)
class MethodResult:
    """Held-out or validation metrics for one buffer policy."""
    method: str
    average_safety_stock: float | None
    cycle_service: float | None
    cycle_service_standard_error: float | None
    unit_fill_rate: float | None
    stockout_frequency: float | None
    average_inventory_exposure: float | None
    planned_cover_mae: float | None
    sample_size: int


@dataclass(frozen=True)
class Tradeoff:
    """Difference from the conventional baseline on the same origins."""
    method: str
    inventory_delta: float | None
    stockout_rate_delta: float | None
    inventory_units_per_service_point: float | None


@dataclass(frozen=True)
class OptimizationResult:
    """Full calibration record, including infeasible outcomes."""
    part_id: int
    service_level: float
    service_metric: str
    train_days: int
    validation_days: int
    test_days: int
    history_days: int
    lead_time_days: int
    candidate_count: int
    validation_sample_size: int
    test_sample_size: int
    feasible: bool
    selected_buffer: int | None
    selected_metric_attainment: float | None
    other_metric_attainment: float | None
    infeasibility_reason: str | None
    candidates: tuple[CandidateEvaluation, ...]
    validation_methods: tuple[MethodResult, ...]
    held_out_methods: tuple[MethodResult, ...]
    held_out_tradeoffs: tuple[Tradeoff, ...]
    assumptions: tuple[str, ...] = OPTIMIZATION_ASSUMPTIONS


@dataclass(frozen=True)
class FixedBufferEngine:
    """SafetyStockEngine that applies one predefined integer buffer."""

    buffer: int

    def __post_init__(self):
        if type(self.buffer) is not int or self.buffer < 0:
            raise ValueError('Candidate buffer must be a nonnegative integer')

    def predict(self, snapshot: PartSnapshot, *, service_level: float = 0.95) -> StockPrediction:
        if type(service_level) not in (int, float) or not isfinite(service_level) \
                or not 0.5 <= service_level < 1:
            raise ValueError('Service level must be in [0, 1)')
        if not isinstance(snapshot, PartSnapshot) or not snapshot.historical_daily_demand:
            raise ValueError('A dated snapshot with demand is required')
        baseline = calculate_baseline(
            on_hand=0.0, historical_daily_demand=snapshot.historical_daily_demand,
            horizon=(), lead_time_days=snapshot.lead_time_days,
            service_factor=NormalDist().inv_cdf(service_level))
        amounts = tuple(Fraction(str(value)) for value in snapshot.historical_daily_demand)
        expected = sum(amounts) / len(amounts) * snapshot.lead_time_days
        try:
            expected_value = float(expected)
        except OverflowError:
            raise ValueError('Lead-time expectation exceeds the supported range') from None
        if not isfinite(expected_value) or expected_value < 0:
            raise ValueError('Invalid lead-time expectation')
        return StockPrediction(
            part_id=snapshot.part_id, as_of=snapshot.as_of, method='fixed_candidate_buffer',
            service_level=service_level, lead_time_days=snapshot.lead_time_days,
            history_days=len(amounts), positive_demand_days=sum(value > 0 for value in amounts),
            daily_standard_deviation=pstdev(snapshot.historical_daily_demand),
            expected_lead_time_demand=expected_value,
            baseline_safety_stock=baseline.conventional_safety_stock,
            predictive_safety_stock=self.buffer, projected_stockout_date=None,
            projected_balance=(), confidence='fixed_candidate', indicators=(),
            assumptions=('Fixed integer candidate buffer supplied by the optimizer.',),
        )


def _quantity(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _offset(period: BacktestPeriod, start: date) -> int:
    return (period.as_of - start).days + 1


def _subset(result: BacktestResult, start: date, lower: int, upper: int,
            part_id: int, level: float, lead: int, history: int):
    periods = tuple(p for p in result.periods if lower <= _offset(p, start) < upper)
    return periods, _summarize(periods, len(periods), part_id, level, lead, history)


def _derive_candidates(values, start, train_days, lead, level, max_buffer):
    train = values[:train_days]
    snapshot = PartSnapshot(part_id=1, as_of=start + timedelta(days=train_days - 1),
                            on_hand=0.0, historical_daily_demand=train,
                            scheduled_horizon=(), lead_time_days=lead)
    prediction = EmpiricalSafetyStockEngine().predict(snapshot, service_level=level)
    amounts = tuple(Fraction(str(value)) for value in train)
    expected = sum(amounts) / len(amounts) * lead
    peak = max((sum(amounts[i:i + lead]) for i in range(len(amounts) - lead + 1)),
               default=Fraction(0))
    observed = max(0, ceil(peak - expected))
    upper = max(prediction.baseline_safety_stock, prediction.predictive_safety_stock or 0,
                observed)
    if upper > max_buffer:
        raise ValueError('Derived candidate buffer exceeds max_buffer')
    return tuple(range(upper + 1))


def _validate(demand, start, level, metric, train, validation, history, lead,
              candidates, max_buffer, part_id, factory):
    if not isinstance(demand, (tuple, list)) or not demand or not all(map(_quantity, demand)):
        raise ValueError('Demand must be a finite nonnegative sequence')
    values = tuple(float(value) for value in demand)
    if type(start) is not date:
        raise ValueError('A demand start date is required')
    if type(level) not in (int, float) or not isfinite(level) or not 0.5 <= level < 1:
        raise ValueError('Service target must be in [0.5, 1)')
    if metric not in ('cycle', 'fill'):
        raise ValueError("Service metric must be 'cycle' or 'fill'")
    if type(lead) is not int or lead <= 0:
        raise ValueError('Lead time must be a positive integer')
    if type(history) is not int or history < max(7, 2 * lead):
        raise ValueError('History window is insufficient for the existing predictive method')
    if type(train) is not int or train < history:
        raise ValueError('Training window must cover at least one full history')
    if type(validation) is not int or validation < lead:
        raise ValueError('Validation window must contain at least one evaluation')
    test_days = len(values) - train - validation
    if test_days < lead:
        raise ValueError('Held-out window must contain at least one evaluation')
    if type(max_buffer) is not int or max_buffer < 0:
        raise ValueError('max_buffer must be a nonnegative integer')
    if type(part_id) is not int or part_id <= 0:
        raise ValueError('Expected a positive part ID')
    if factory is not None and not callable(factory):
        raise ValueError('Expected an engine factory callable')
    if candidates is not None:
        if not isinstance(candidates, (tuple, list)) or not candidates:
            raise ValueError('Candidates must be a nonempty sequence')
        if not all(type(value) is int and value >= 0 for value in candidates):
            raise ValueError('Candidate buffers must be nonnegative integers')
        candidates = tuple(sorted(set(candidates)))
        if candidates[-1] > max_buffer:
            raise ValueError('Candidate buffer exceeds max_buffer')
    try:
        start + timedelta(days=len(values) - 1)
    except OverflowError:
        raise ValueError('Demand dates exceed the supported range') from None
    return values, candidates, factory if factory is not None else FixedBufferEngine


def _attainment(summary: BacktestSummary, metric: str) -> float | None:
    if metric == 'cycle':
        return summary.predictive_service_level_attainment
    return summary.predictive_fill_rate


def _method_result(name, summary):
    baseline = name == 'baseline'
    cycle = (summary.baseline_service_level_attainment if baseline
             else summary.predictive_service_level_attainment)
    standard_error = (sqrt(cycle * (1 - cycle) / summary.comparable_origins)
                      if cycle is not None and summary.comparable_origins else None)
    return MethodResult(
        method=name,
        average_safety_stock=(summary.baseline_average_safety_stock if baseline
                              else summary.predictive_average_safety_stock),
        cycle_service=cycle, cycle_service_standard_error=standard_error,
        unit_fill_rate=(summary.baseline_fill_rate if baseline else summary.predictive_fill_rate),
        stockout_frequency=(summary.baseline_stockout_rate if baseline
                            else summary.predictive_stockout_rate),
        average_inventory_exposure=(summary.baseline_average_inventory_exposure if baseline
                                    else summary.predictive_average_inventory_exposure),
        planned_cover_mae=(summary.baseline_mean_absolute_error if baseline
                           else summary.predictive_mean_absolute_error),
        sample_size=summary.comparable_origins,
    )


def _tradeoffs(methods):
    baseline = methods[0]
    results = []
    for method in methods[1:]:
        inventory = None
        stockout = None
        per_point = None
        if (method.average_inventory_exposure is not None
                and baseline.average_inventory_exposure is not None):
            inventory = method.average_inventory_exposure - baseline.average_inventory_exposure
        if (method.stockout_frequency is not None
                and baseline.stockout_frequency is not None):
            stockout = method.stockout_frequency - baseline.stockout_frequency
        gain = -stockout * 100 if stockout is not None else 0
        if inventory is not None and gain > 0:
            per_point = inventory / gain
        results.append(Tradeoff(method.method, inventory, stockout, per_point))
    return tuple(results)


def optimize_safety_stock(*, demand: Sequence[float], start: date,
                          service_level: float = 0.95, service_metric: str = 'cycle',
                          train_days: int, validation_days: int, history_days: int,
                          lead_time_days: int, candidates: Sequence[int] | None = None,
                          max_buffer: int = 250, part_id: int = 1,
                          engine_factory: Callable[[int], object] | None = None
                          ) -> OptimizationResult:
    """Select the minimum qualifying integer buffer without touching held-out demand."""
    values, candidates, factory = _validate(
        demand, start, service_level, service_metric, train_days, validation_days,
        history_days, lead_time_days, candidates, max_buffer, part_id, engine_factory)
    if candidates is None:
        candidates = _derive_candidates(values, start, train_days, lead_time_days,
                                        service_level, max_buffer)
    validation_end = train_days + validation_days
    common = dict(start=start, lead_time_days=lead_time_days,
                  history_days=history_days, service_level=service_level, part_id=part_id)

    evaluations = []
    summaries = {}
    for buffer in candidates:
        candidate_result = run_backtest(demand=values[:validation_end],
                                        engine=factory(buffer), **common)
        _, summary = _subset(candidate_result, start, train_days, validation_end,
                             part_id, service_level, lead_time_days, history_days)
        attainment = _attainment(summary, service_metric)
        qualifies = attainment is not None and attainment + TOLERANCE >= service_level
        summaries[buffer] = summary
        evaluations.append(CandidateEvaluation(
            buffer=buffer, sample_size=summary.comparable_origins,
            cycle_service=summary.predictive_service_level_attainment,
            unit_fill_rate=summary.predictive_fill_rate,
            stockout_frequency=summary.predictive_stockout_rate,
            average_inventory_exposure=summary.predictive_average_inventory_exposure,
            planned_cover_mae=summary.predictive_mean_absolute_error,
            qualifies=qualifies))
    qualifying = tuple(item for item in evaluations if item.qualifies)
    selected = min((item.buffer for item in qualifying), default=None)
    best = max(evaluations, key=lambda item: (
        0 if item.qualifies else 1,
        -(_attainment_value(item, service_metric) or 0),
        item.buffer))

    validation_default = run_backtest(demand=values[:validation_end], **common)
    _, validation_summary = _subset(validation_default, start, train_days, validation_end,
                                    part_id, service_level, lead_time_days, history_days)
    validation_methods = [_method_result('baseline', validation_summary),
                          _method_result('predictive', validation_summary)]
    if selected is not None:
        validation_methods.append(_method_result('optimized', summaries[selected]))

    full_default = run_backtest(demand=values, **common)
    _, test_summary = _subset(full_default, start, validation_end, len(values),
                              part_id, service_level, lead_time_days, history_days)
    held_out = [_method_result('baseline', test_summary),
                _method_result('predictive', test_summary)]
    if selected is not None:
        selected_result = run_backtest(demand=values, engine=factory(selected), **common)
        _, selected_summary = _subset(selected_result, start, validation_end, len(values),
                                      part_id, service_level, lead_time_days, history_days)
        held_out.append(_method_result('optimized', selected_summary))

    reason = None
    attainment = other = None
    if selected is None:
        best_value = _attainment_value(best, service_metric)
        reason = (f'No candidate met {service_metric} target {service_level} on '
                  f'{best.sample_size} validation origins; best was {best_value} '
                  f'at buffer {best.buffer}.')
    else:
        chosen = next(item for item in evaluations if item.buffer == selected)
        attainment = _attainment_value(chosen, service_metric)
        other = _attainment_value(
            chosen, 'fill' if service_metric == 'cycle' else 'cycle')
    return OptimizationResult(
        part_id=part_id, service_level=service_level, service_metric=service_metric,
        train_days=train_days, validation_days=validation_days,
        test_days=len(values) - validation_end, history_days=history_days,
        lead_time_days=lead_time_days, candidate_count=len(candidates),
        validation_sample_size=best.sample_size,
        test_sample_size=test_summary.comparable_origins,
        feasible=selected is not None, selected_buffer=selected,
        selected_metric_attainment=attainment, other_metric_attainment=other,
        infeasibility_reason=reason, candidates=tuple(evaluations),
        validation_methods=tuple(validation_methods), held_out_methods=tuple(held_out),
        held_out_tradeoffs=_tradeoffs(held_out))


def _attainment_value(evaluation: CandidateEvaluation, metric: str) -> float | None:
    return evaluation.cycle_service if metric == 'cycle' else evaluation.unit_fill_rate
