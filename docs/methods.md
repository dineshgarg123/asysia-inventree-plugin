# Demand history and planning methods

## Historical demand from InvenTree 1.7.7

### Integration contract

Use a trusted server-side provider bound to the current user. The host must authorize part, stock, audit and (for shipment mode) sales allocation and shipment access, establish the exact permitted locations, provide on-hand inventory for that same scope and confirm uninterrupted tracking and retention. Bind the HTTPS client to credentials authorized for that audit query. The API filters by parent part and model permissions, not by source location. Only run this in a trusted process permitted to read those rows. Never expose raw audit pages to a restricted client.

```python
from asysia_inventory.history import HistoricalDemandSource, HistoryScope

def read_history(client, part_id, grant_for_user, zone):
    # grant_for_user returns None on denial or a trusted grant for this part.
    def authorize(pk):
        grant = grant_for_user(pk)
        if grant is None:
            return None
        return HistoryScope(
            snapshot=grant.scoped_snapshot,
            complete_from=grant.first_complete_local_date,
            locations=frozenset(grant.allowed_location_ids),
            voided_events=frozenset(grant.verified_voided_audit_ids),
        )

    source = HistoricalDemandSource(client, authorize, days=90, zone=zone)
    return source.get_part_snapshot(part_id)
```

Only pass `locations=None` when all locations are explicitly authorized. An empty set denies access. Use exact source location IDs, expanding authorized sublocations in the host. A filtered snapshot must never start from the unfiltered part aggregate. Set `snapshot.as_of` to the exclusive end date in the selected IANA timezone. Keep lead time unknown until independently verified. No plugin endpoint or live provider is enabled by this example.

Choose 30, 90 (default) or 180 **completed calendar days**. The first observation is for `as_of - days`, the last for `as_of - 1 day`. UTC is the default. Server date bounds include padding for timezone differences. Offset-aware audit timestamps are converted to local dates before aggregation, including daylight saving transitions. Sales orders use the shipment business date directly. Direct customer assignments and manufacturing use local audit dates. The result is a new PartSnapshot with only historical_daily_demand replaced.

### Authoritative movement records in 1.7.7

The pinned stock model uses AuditLogEntry for named stock events. There is no separate active StockTracking model in stock/models.py. StockItem records current state. Its creation_date, quantity, part and location do not establish any sale. An audit CREATE (action 0) with event_type 1 describes new stock, even when its changes include all those fields.

| Business event | Quantity and part | Date and location |
|---|---|---|
| Completed sales order shipment | SalesOrderAllocation.quantity and item.part_id, linked through shipment_id and line.order_id | SalesOrderShipment.shipment_date must be set. The allocation exposes current item.location, which completion normally clears. Use the stock event's old location for historical scope. |
| Direct dispatch | StockItem.allocateToCustomer records a customer assignment and quantity on event 100 | Audit timestamp and old location when present. This is a manual dispatch, not evidence of a sales invoice. |
| Build consumption | BuildItem is an allocation that may be removed. Use consumed stock event 57 or component installation 30 with buildorder and actual component quantity. | Audit timestamp, parent part and old source location when recorded. Build completion can occur later. |
| Customer return | ReturnOrderLineItem.quantity and item.part_id, plus stock event 80, or direct return 105 | received_date for received lines, audit timestamp for direct returns. Stock changes record the destination when present. |
| Internal transfer | TransferOrderAllocation.item and quantity, TransferOrderLineItem.transferred and actual StockItem move or removal | TransferOrder.complete_date, take_from and destination describe the order. The stock event gives actual movement time and recorded locations. A consuming transfer can produce a manual removal. |
| Adjustments | StockItem.stocktake, add_stock and take_stock record counts, additions or removals. A resulting balance is not the quantity consumed. | Audit timestamp and parent part. Unchanged locations may be absent from field changes. |

The [shipment completion task](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/order/tasks.py) completes allocations and sets the shipment date in a transaction. The [allocation API](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/order/api.py) and [serializers](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/order/serializers.py) expose the linked records. Shipment mode reads GET /api/order/so-allocation/ for the exact part, requests shipment_detail and checks the date itself. Assignment to a shipment or a closed order alone is insufficient.

The extractor reconciles each event 60 with one completed allocation by stock item and sales order. InvenTree can repoint an allocation to a newly split item. Both records must agree on part and quantity. Only one quantity is added, on the shipment date. Missing counterparts, conflicting IDs or ambiguous matches prevent publication. The allocation endpoint is scanned across dates for the part within the pagination limits. Missing audit evidence for a backdated shipment outside the padded audit scan blocks extraction. Deleted stock can also remove linked allocations. Retention and full visibility must be verified independently.

### Movement rules

The [1.7.7 audit API](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/audit/api.py) accepts GET /api/audit/ with model_type=part.part, model_id, include_children, min_date and max_date. The [serializer](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/audit/serializers.py) exposes the audit pk, timestamp, object_pk (stock item), parent_object_pk (part), event_type, changes and deltas. Only stock.stockitem children of the authorized part are evaluated.

| StockHistoryCode | Interpretation | Gross demand treatment |
|---|---|---|
| 60, 100 | Sales order shipment, direct customer dispatch | Require completed allocation for 60 and a customer-linked update for 100 |
| 57, 30 | Build consumption, component installed into an assembly | Only mode='manufacturing' counts these. Installation requires a build reference |
| 35, 50, 55, 56 | Parent installation and build outputs | Exclude |
| 20 | Warehouse move | Exclude |
| 70 | Purchase receipt | Exclude |
| 5, 6, 10–13, 25 | Edits, counts, manual changes and serialization | Exclude even when stock decreases |
| 15, 31, 36, 80, 105 | Returns, removals and related parent entries | Never add consumption or subtract physical returns from gross demand |
| 1, 40, 42, 45–48 | Creation, splits, merges, disassembly and conversion | Exclude |
| 0, unknown codes | Legacy or unsupported classification | Reject history |

See the pinned [codes](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/stock/status_codes.py), [stock](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/stock/models.py), [shipment](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/order/models.py), [build](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/build/models.py) and [audit persistence](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/audit/models.py) implementations.

Use positive deltas.quantity or, only for a named outbound CREATE, changes.quantity from null to the split quantity. Never infer demand from a parent's remaining balance. Restricted scopes require changes.location[0] at dispatch. A split without a provable source location blocks scoped extraction. No current-location substitution is made.

The REST adapter rejects repeated primary keys. For other sources the extractor counts identical duplicate events once. Conflicting identities, overlapping pages and repeated outbound stock items without intervening return evidence fail closed. A physical return permits later shipment of that item. For a true cancellation, supply the verified original audit pk in voided_events. There is no universal reversal link. Do not certify complete coverage when cancellations or partial reversals remain unresolved. Generic changes with no event code do not count and ambiguous customer, order or consumption changes block the series.

### Completeness and verification

Zero-fill gaps only after the authorized provider certifies the entire window, a counted scan completes and stock records exist in the window. An empty window is unavailable even if a part exists. A verified window containing only non-demand movements can yield all zeros. The API cannot independently prove retention or detect every concurrent edit. Use stable data and withhold the grant on gaps, redaction or uncertain scope.

Handle PermissionError as denied access, HistoryUnavailable as unavailable observations and other InvenTreeError exceptions as failed reads. Never replace failures with a zero series. Validate timestamps, ordering and complete coverage with your own host before granting access.

## Standalone predictive safety stock

The plugin uses the read-only empirical model in `asysia_inventory/predictive.py`. It accepts a PartSnapshot directly. Use the authorized history provider described above and supply a verified fixed lead time in whole days. The engine has no network or database access. The existing plugin endpoints call it and report its conventional baseline alongside the empirical safety stock.

```python
from asysia_inventory.predictive import EmpiricalSafetyStockEngine, SafetyStockEngine

def plan(history_source, part_id, engine: SafetyStockEngine):
    snapshot = history_source.get_part_snapshot(part_id)
    return engine.predict(snapshot, service_level=0.95)

# With a configured HistoricalDemandSource
# result = plan(history_source, 7, EmpiricalSafetyStockEngine())
```

The service level is the target probability of covering an entire replenishment cycle, expressed as a fraction from 0.5 inclusive to 1 exclusive. It is not a unit fill rate or a guaranteed outcome. At the same target, the engine calls the unchanged baseline with the standard normal quantile as its service factor. Direct callers of calculate_baseline retain the existing default factor of 1.65.

For N consecutive days and lead time L, sum every contiguous L-day window, including zero days. Sort the N−L+1 sums and select the one-based rank ceil(service level × window count). Predictive safety stock is the nonnegative ceiling of that sum minus L times the historical daily mean. This empirical method preserves within-window clustering. It assumes future demand resembles the observations and does not model trend, seasonality, censored sales or lead-time variability.

For 28 zeros followed by 15 and 10 units, a two-day lead time produces 29 windows. At 95%, rank 28 gives 15 units against expected lead-time demand of 1.667. The empirical buffer is 14 units and the conventional buffer is 8. Confidence is low because only two days had demand. These are synthetic results.

- Missing history, missing lead time and invalid inputs raise ValueError. An observed all-zero history is valid.
- Below seven observations or two full lead-time cycles, predictive stock is None and confidence is insufficient. The baseline and any supplied projection remain available.
- Confidence is low for fewer than five active days, at least half the days without demand, or fewer than one expected exceedance across non-overlapping cycles. Otherwise it is moderate. These are sample diagnostics, not calibrated probabilities. A rare spike may lie above the selected percentile and leave a zero buffer.
- Supplied forecasts and receipts determine projected balances on the specified dates. Without a horizon and with sufficient history, the model projects daily mean demand from the day after the snapshot through one lead time, assuming no receipts. First stockout means a strictly negative closing balance. An empty projection is unavailable. Neither buffer adds inventory.


## Offline historical backtesting

`asysia_inventory/backtest.py` evaluates both methods on rolling origins without network, database or ERP access:

```python
from asysia_inventory.backtest import run_backtest, synthetic_dataset

data = synthetic_dataset('clustered', days=60, seed=3554)
result = run_backtest(demand=data.demand, start=data.start,
                      lead_time_days=3, history_days=15, service_level=0.95)
print(result.summary)
```

Each origin sees only the prior `history_days` observations; the following `lead_time_days` are held out as realized demand. Both methods receive the same history, lead time and normal-quantile service factor, with no scheduled receipts. The pure point forecast is the same observed mean lead-time demand for both methods; reported MAE, bias and RMSE compare each service-adjusted planned cover (mean plus buffer) with realized lead-time demand, so they are inventory-position errors, not pure demand-forecast errors. Simulation starts with that planned cover as on-hand stock; unmet demand is lost, balances are floored at zero, and no replenishment is assumed. Stockout rate, cycle service attainment, fill rate and average closing inventory are summarized over origins where the predictive buffer is defined. Below the engine's history threshold, predictive metrics are `None` and the origin is excluded from both method summaries. The model does not implement Garg’s Principle.

## Service-level buffer optimization

`asysia_inventory/optimizer.py` adds optional integer-buffer calibration without changing the baseline or predictive methods:

```python
from asysia_inventory.backtest import synthetic_dataset
from asysia_inventory.optimizer import optimize_safety_stock

data = synthetic_dataset('clustered', days=60, seed=3554)
result = optimize_safety_stock(demand=data.demand, start=data.start,
                              service_level=0.95, service_metric='cycle',
                              train_days=20, validation_days=20,
                              history_days=10, lead_time_days=3)
print(result.feasible, result.selected_buffer, result.held_out_methods)
```

Candidates are whole-unit buffers generated from the training prefix only. The smallest candidate meeting the chosen target on validation origins is selected; `fill` and `cycle` are reported separately and only the chosen metric controls qualification. If no candidate qualifies, `feasible` is `False` and `selected_buffer` is `None`. The selected buffer is evaluated once on held-out origins, with sample sizes, binomial cycle-service standard errors and inventory-versus-stockout tradeoffs against both existing methods. The optimizer is not Garg’s Principle.

## Deterministic replenishment simulation

`asysia_inventory/simulation.py` runs deterministic daily inventory experiments with in-memory simulated purchase orders. It uses demand supplied by the caller, a seeded supplier lead-time scenario and either the conventional, predictive or fixed-buffer optimized policy. It never contacts InvenTree, writes stock or places real purchase orders. It does not implement Garg’s Principle.

```python
from asysia_inventory.backtest import synthetic_dataset
from asysia_inventory.simulation import (
    ConventionalPolicy, OptimizedPolicy, PredictivePolicy,
    compare_policies, supplier_scenario,
)

data = synthetic_dataset('steady', days=60, seed=3554)
supplier = supplier_scenario('delayed', max_orders=30, seed=3554)
results = compare_policies(
    policies=(ConventionalPolicy(), PredictivePolicy(), OptimizedPolicy(2)),
    supplier=supplier,
    demand=data.demand, start=data.start, opening_on_hand=20.0,
    history_days=15, simulation_start_offset=40, lead_time_days=3,
    mode='backorder',
)
for result in results:
    print(result.policy, result.cycle_service, result.unit_fill_rate,
          result.average_on_hand, result.average_inventory_position)
```

Each day processes opening stock, supplier receipts, backorder settlement, customer demand, one reorder decision and metrics. Inventory position is on-hand plus on-order minus backorders. A single open simulated purchase order prevents duplicate reorder decisions; supplier receipts are not demand and internal transfers are never treated as external replenishment. Unmet demand is either lost or backordered, and on-hand never goes below zero. Holding cost is closing on-hand times its daily rate; unmet units incur shortage cost and residual backorders accrue a daily carry cost. Forecast stockout dates remain informational; actual stockout days come from the simulation. Conservation counts physical units only: opening stock plus ordered units equals closing on-hand plus on-order plus served units.

`stable`, `variable` and `delayed` scenarios use seeded per-order lead times. The same demand, supplier and costs apply to every policy in `compare_policies`. On the synthetic steady dataset above, with 20 simulated days, 15 history days, opening stock 20, a three-day base lead, backorder mode and seed 3554, the results were:

| Supplier | Policy | Cycle service | Unit fill | Stockout days | Avg on-hand | Avg inventory position | POs |
|---|---|---:|---:|---:|---:|---:|---:|
| stable | conventional | 1.00 | 1.00 | 0 | 10.30 | 22.00 | 6 |
| stable | predictive | 1.00 | 1.00 | 0 | 10.20 | 21.75 | 6 |
| stable | optimized | 1.00 | 1.00 | 0 | 10.20 | 21.75 | 6 |
| variable | conventional | 0.90 | 1.00 | 2 | 10.05 | 21.40 | 5 |
| variable | predictive | 0.90 | 1.00 | 2 | 9.90 | 21.25 | 5 |
| variable | optimized | 0.90 | 1.00 | 2 | 9.80 | 21.05 | 5 |
| delayed | conventional | 0.90 | 0.96 | 2 | 6.70 | 21.30 | 5 |
| delayed | predictive | 0.90 | 0.96 | 2 | 6.70 | 21.10 | 5 |
| delayed | optimized | 0.90 | 0.96 | 2 | 6.70 | 21.10 | 5 |

Cycle service is the share of simulated days with no unmet demand or carried backorders. Unit fill counts eventual service, including backorders settled by later receipts, so it can exceed cycle service. These are synthetic, seed-dependent results, not a performance guarantee.
