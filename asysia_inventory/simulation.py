"""Deterministic offline simulation of replenishment and variable supplier lead times.

The simulator uses only supplied demand and in-memory simulated purchase orders.
It never contacts an ERP, changes inventory records or implements Garg's Principle.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil, isfinite
from random import Random
from statistics import NormalDist, mean
from typing import Protocol, Sequence

from .baseline import calculate_baseline
from .inventree_adapter import PartSnapshot
from .optimizer import FixedBufferEngine, optimize_safety_stock
from .predictive import EmpiricalSafetyStockEngine


SIMULATION_ASSUMPTIONS = (
    'Day order: opening stock, supplier receipts, backorder settlement, customer demand, reorder evaluation, metrics.',
    'Physical on-hand is floored at zero; unmet demand is either lost or backordered, never negative stock.',
    'One open simulated purchase order prevents duplicate reorders from daily evaluation.',
    'Supplier receipts are not customer demand; warehouse transfers are not external supply.',
    'Inventory position is on-hand plus on-order minus backorders.',
    'Conservation counts physical units only; backorders and lost demand are not inventory sources or sinks.',
    'Holding cost uses closing on-hand times its daily rate; unmet units incur shortage cost.',
    'Residual backorders accrue a per-unit daily carry cost.',
    'Forecasted stockout dates are informational only; actual stockout days come from this simulation.',
)


@dataclass(frozen=True)
class SupplierScenario:
    """Pre-sampled supplier lead time for each simulated purchase order."""
    name: str
    lead_times: tuple[int, ...]
    seed: int
    assumptions: tuple[str, ...]

    def __post_init__(self):
        if (type(self.lead_times) is not tuple
                or any(type(n) is not int or not 1 <= n <= (date.max - date.min).days
                       for n in self.lead_times)):
            raise ValueError('Supplier lead times must be positive whole days within date range')

    def lead_time_for(self, order_index: int) -> int:
        if type(order_index) is not int or not 0 <= order_index < len(self.lead_times):
            raise IndexError('Supplier lead-time scenario exhausted')
        return self.lead_times[order_index]


@dataclass(frozen=True)
class SimulatedPurchaseOrder:
    """In-memory order record, not a purchase order in any external system."""
    sequence: int
    order_day: date
    receipt_day: date
    quantity: int
    lead_time_days: int


@dataclass(frozen=True)
class PolicyParameters:
    """Integer reorder parameters derived from strictly prior demand."""
    method: str
    as_of: date
    reorder_point: int
    order_up_to: int
    expected_daily_demand: float
    safety_stock: int
    forecast_stockout_date: date | None
    notes: tuple[str, ...] = ()


class ReplenishmentPolicy(Protocol):
    name: str

    def parameters(self, *, as_of: date, history: Sequence[float], lead_time_days: int,
                   service_level: float, minimum_order_qty: int) -> PolicyParameters:
        ...


@dataclass(frozen=True)
class DailyState:
    day: date
    opening_on_hand: float
    receipts: float
    settled_backorders: float
    demand: float
    served: float
    lost: float
    backordered: float
    orders_placed: tuple[SimulatedPurchaseOrder, ...]
    closing_on_hand: float
    on_order: float
    backorders: float
    inventory_position: float
    stockout: bool
    forecast_stockout_date: date | None
    reorder_point: int


@dataclass(frozen=True)
class SimulationResult:
    policy: str
    mode: str
    supplier: str
    initial_on_hand: float
    days: tuple[DailyState, ...]
    total_purchase_orders: int
    total_ordered_quantity: int
    total_receipts: float
    total_demand: float
    total_served: float
    total_lost: float
    total_backordered: float
    stockout_days: int
    cycle_service: float
    unit_fill_rate: float
    average_on_hand: float
    average_inventory_position: float
    average_on_order: float
    ending_backorders: float
    holding_cost: float
    shortage_cost: float
    inventory_conservation_error: float
    forecast_stockout_dates: tuple[date | None, ...]
    assumptions: tuple[str, ...] = SIMULATION_ASSUMPTIONS


class ConventionalPolicy:
    name = 'conventional'

    def parameters(self, *, as_of, history, lead_time_days, service_level,
                   minimum_order_qty) -> PolicyParameters:
        baseline = calculate_baseline(
            on_hand=0.0, historical_daily_demand=history, horizon=(),
            lead_time_days=lead_time_days, service_factor=NormalDist().inv_cdf(service_level))
        daily = baseline.average_daily_demand
        quantity = max(minimum_order_qty, ceil(daily * lead_time_days - 1e-12))
        return PolicyParameters(
            method=self.name, as_of=as_of, reorder_point=baseline.reorder_point,
            order_up_to=baseline.reorder_point + quantity,
            expected_daily_demand=daily,
            safety_stock=baseline.conventional_safety_stock,
            forecast_stockout_date=None)


class PredictivePolicy:
    name = 'predictive'

    def parameters(self, *, as_of, history, lead_time_days, service_level,
                   minimum_order_qty) -> PolicyParameters:
        snapshot = PartSnapshot(part_id=1, as_of=as_of, on_hand=0.0,
                                historical_daily_demand=tuple(history),
                                scheduled_horizon=(), lead_time_days=lead_time_days)
        prediction = EmpiricalSafetyStockEngine().predict(snapshot, service_level=service_level)
        notes = ()
        stock = prediction.predictive_safety_stock
        if stock is None:
            stock = prediction.baseline_safety_stock
            notes = ('Predictive buffer unavailable; baseline buffer used as fallback.',)
        expected = prediction.expected_lead_time_demand
        quantity = max(minimum_order_qty, ceil(expected - 1e-12))
        return PolicyParameters(
            method=self.name, as_of=as_of,
            reorder_point=ceil(expected + stock - 1e-12),
            order_up_to=ceil(expected + stock - 1e-12) + quantity,
            expected_daily_demand=expected / lead_time_days, safety_stock=stock,
            forecast_stockout_date=prediction.projected_stockout_date, notes=notes)


@dataclass(frozen=True)
class OptimizedPolicy:
    buffer: int
    name = 'optimized'

    def __post_init__(self):
        if type(self.buffer) is not int or self.buffer < 0:
            raise ValueError('Optimized buffer must be a nonnegative integer')

    def parameters(self, *, as_of, history, lead_time_days, service_level,
                   minimum_order_qty) -> PolicyParameters:
        snapshot = PartSnapshot(part_id=1, as_of=as_of, on_hand=0.0,
                                historical_daily_demand=tuple(history),
                                scheduled_horizon=(), lead_time_days=lead_time_days)
        prediction = FixedBufferEngine(self.buffer).predict(snapshot,
                                                            service_level=service_level)
        expected = prediction.expected_lead_time_demand
        quantity = max(minimum_order_qty, ceil(expected - 1e-12))
        return PolicyParameters(
            method=self.name, as_of=as_of,
            reorder_point=ceil(expected + self.buffer - 1e-12),
            order_up_to=ceil(expected + self.buffer - 1e-12) + quantity,
            expected_daily_demand=expected / lead_time_days, safety_stock=self.buffer,
            forecast_stockout_date=None)


def supplier_scenario(name: str, *, max_orders: int, base_lead: int = 3,
                      seed: int = 3554) -> SupplierScenario:
    """Generate a seeded lead-time list for external supplier deliveries."""
    if name not in ('stable', 'variable', 'delayed'):
        raise ValueError('Unknown supplier scenario')
    if type(max_orders) is not int or max_orders <= 0:
        raise ValueError('max_orders must be a positive integer')
    if type(base_lead) is not int or base_lead <= 0:
        raise ValueError('base_lead must be a positive integer')
    if type(seed) is not int:
        raise ValueError('Seed must be an integer')
    rng = Random(seed)
    if name == 'stable':
        leads = (base_lead,) * max_orders
        note = 'Every order arrives exactly base_lead days after placement.'
    elif name == 'variable':
        leads = tuple(rng.randint(max(1, base_lead - 1), base_lead + 2)
                      for _ in range(max_orders))
        note = 'Each order uses a seeded discrete uniform lead time around base_lead.'
    else:
        leads = tuple(base_lead + (rng.randint(1, 3) if rng.random() < 0.2 else 0)
                      for _ in range(max_orders))
        note = 'Each order has a seeded 20% chance of a 1 to 3 day supplier delay.'
    return SupplierScenario(name=name, lead_times=leads, seed=seed, assumptions=(note,))


def optimized_buffer(*, demand: Sequence[float], start: date, service_level: float,
                     train_days: int, validation_days: int, history_days: int,
                     lead_time_days: int, service_metric: str = 'cycle') -> int | None:
    """Select a fixed buffer from training/validation only, or report infeasibility."""
    result = optimize_safety_stock(
        demand=demand, start=start, service_level=service_level,
        service_metric=service_metric, train_days=train_days,
        validation_days=validation_days, history_days=history_days,
        lead_time_days=lead_time_days)
    return result.selected_buffer if result.feasible else None


def _quantity(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _validate(demand, start, opening_on_hand, supplier, policy, history_days,
              simulation_start_offset, lead_time_days, service_level, minimum_order_qty,
              mode, holding_cost, shortage_cost, backorder_cost):
    if not isinstance(demand, (tuple, list)) or not demand or not all(map(_quantity, demand)):
        raise ValueError('Demand must be a finite nonnegative sequence')
    values = tuple(float(value) for value in demand)
    if type(start) is not date:
        raise ValueError('A demand start date is required')
    if not _quantity(opening_on_hand):
        raise ValueError('Opening on-hand must be finite and nonnegative')
    if not isinstance(supplier, SupplierScenario):
        raise ValueError('A supplier scenario is required')
    if not callable(getattr(policy, 'parameters', None)):
        raise ValueError('Expected a replenishment policy')
    if type(history_days) is not int or history_days <= 0:
        raise ValueError('History window must be a positive integer')
    if (type(simulation_start_offset) is not int or simulation_start_offset < history_days
            or simulation_start_offset >= len(values)):
        raise ValueError('Simulation start must leave history and at least one day')
    if type(lead_time_days) is not int or lead_time_days <= 0:
        raise ValueError('Lead time must be a positive integer')
    if type(service_level) not in (int, float) or not isfinite(service_level) \
            or not 0.5 <= service_level < 1:
        raise ValueError('Service level must be in [0.5, 1)')
    if type(minimum_order_qty) is not int or minimum_order_qty < 0:
        raise ValueError('Minimum order quantity must be a nonnegative integer')
    if mode not in ('lost_sales', 'backorder'):
        raise ValueError("Mode must be 'lost_sales' or 'backorder'")
    for name, cost in (('holding', holding_cost), ('shortage', shortage_cost),
                       ('backorder', backorder_cost)):
        if not _quantity(cost):
            raise ValueError(f'{name} cost must be finite and nonnegative')
    try:
        start + timedelta(days=len(values) - 1)
    except OverflowError:
        raise ValueError('Demand dates exceed the supported range') from None
    return values


def simulate(*, demand: Sequence[float], start: date, opening_on_hand: float,
             supplier: SupplierScenario, policy: ReplenishmentPolicy,
             history_days: int, simulation_start_offset: int, lead_time_days: int,
             service_level: float = 0.95, minimum_order_qty: int = 0,
             mode: str = 'backorder', holding_cost_per_unit_day: float = 0.01,
             shortage_cost_per_unit: float = 1.0,
             backorder_cost_per_unit_day: float = 0.05) -> SimulationResult:
    """Run one deterministic daily inventory simulation."""
    values = _validate(demand, start, opening_on_hand, supplier, policy, history_days,
                       simulation_start_offset, lead_time_days, service_level,
                       minimum_order_qty, mode, holding_cost_per_unit_day,
                       shortage_cost_per_unit, backorder_cost_per_unit_day)
    on_hand = float(opening_on_hand)
    on_order = 0.0
    backorders = 0.0
    outstanding = []
    all_orders = []
    states = []
    totals = dict(receipts=0.0, demand=0.0, served=0.0, lost=0.0, backordered=0.0,
                  holding=0.0, shortage=0.0, stockouts=0)
    for offset in range(simulation_start_offset, len(values)):
        day = start + timedelta(days=offset)
        opening = on_hand
        due = sorted((order for order in outstanding if order.receipt_day == day),
                     key=lambda order: order.sequence)
        receipts = sum(order.quantity for order in due)
        for order in due:
            outstanding.remove(order)
        on_hand += receipts
        on_order -= receipts
        totals['receipts'] += receipts

        settled = min(on_hand, backorders)
        on_hand -= settled
        backorders -= settled
        totals['served'] += settled

        demand_day = values[offset]
        served_now = min(on_hand, demand_day)
        on_hand -= served_now
        unmet = demand_day - served_now
        totals['served'] += served_now
        totals['demand'] += demand_day
        if mode == 'lost_sales':
            lost, backordered = unmet, 0.0
        else:
            lost, backordered = 0.0, unmet
            backorders += unmet
        totals['lost'] += lost
        totals['backordered'] += backordered
        stockout = unmet > 0 or backorders > 0
        totals['stockouts'] += bool(stockout)

        position = on_hand + on_order - backorders
        as_of = day - timedelta(days=1)
        history = values[offset - history_days:offset]
        parameters = policy.parameters(
            as_of=as_of, history=history, lead_time_days=lead_time_days,
            service_level=service_level, minimum_order_qty=minimum_order_qty)
        orders = []
        if position <= parameters.reorder_point and not outstanding:
            quantity = max(minimum_order_qty,
                           ceil(parameters.order_up_to - position - 1e-12))
            if quantity > 0:
                order_index = len(all_orders)
                try:
                    lead = supplier.lead_time_for(order_index)
                except IndexError:
                    raise ValueError('Supplier lead-time scenario exhausted') from None
                if lead > (date.max - day).days:
                    raise ValueError('Receipt date exceeds supported range')
                order = SimulatedPurchaseOrder(
                    sequence=order_index, order_day=day,
                    receipt_day=day + timedelta(days=lead), quantity=quantity,
                    lead_time_days=lead)
                orders.append(order)
                outstanding.append(order)
                all_orders.append(order)
                on_order += quantity

        closing_position = on_hand + on_order - backorders
        totals['holding'] += on_hand * holding_cost_per_unit_day
        totals['shortage'] += (unmet * shortage_cost_per_unit
                               + backorders * backorder_cost_per_unit_day)
        states.append(DailyState(
            day=day, opening_on_hand=opening, receipts=receipts,
            settled_backorders=settled, demand=demand_day, served=settled + served_now,
            lost=lost, backordered=backordered, orders_placed=tuple(orders),
            closing_on_hand=on_hand, on_order=on_order, backorders=backorders,
            inventory_position=closing_position, stockout=stockout,
            forecast_stockout_date=parameters.forecast_stockout_date,
            reorder_point=parameters.reorder_point))

    days = tuple(states)
    count = len(days)
    ordered_qty = sum(order.quantity for order in all_orders)
    conservation = (float(opening_on_hand) + ordered_qty
                    - (on_hand + on_order + totals['served']))
    return SimulationResult(
        policy=policy.name, mode=mode, supplier=supplier.name,
        initial_on_hand=float(opening_on_hand), days=days,
        total_purchase_orders=len(all_orders),
        total_ordered_quantity=ordered_qty,
        total_receipts=totals['receipts'], total_demand=totals['demand'],
        total_served=totals['served'], total_lost=totals['lost'],
        total_backordered=totals['backordered'], stockout_days=totals['stockouts'],
        cycle_service=(count - totals['stockouts']) / count,
        unit_fill_rate=(totals['served'] / totals['demand'] if totals['demand'] else 1.0),
        average_on_hand=mean(state.closing_on_hand for state in days),
        average_inventory_position=mean(state.inventory_position for state in days),
        average_on_order=mean(state.on_order for state in days),
        ending_backorders=backorders, holding_cost=totals['holding'],
        shortage_cost=totals['shortage'], inventory_conservation_error=conservation,
        forecast_stockout_dates=tuple(state.forecast_stockout_date for state in days))


def compare_policies(*, policies: Sequence[ReplenishmentPolicy], supplier: SupplierScenario,
                     **simulation) -> tuple[SimulationResult, ...]:
    """Apply the same demand, supplier and cost settings to each policy."""
    if not isinstance(policies, (tuple, list)) or not policies:
        raise ValueError('At least one policy is required')
    return tuple(simulate(policy=policy, supplier=supplier, **simulation)
                 for policy in policies)
