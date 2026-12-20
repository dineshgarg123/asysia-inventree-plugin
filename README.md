# ASYSIA Predictive Inventory Intelligence v0.1 for InvenTree

Private beta source distribution, version `0.1.0.dev0`. The installed distribution is `asysia-inventree-plugin`; its import packages are `asysia_inventory` and `asysia_inventree_plugin`. The plugin provides read-only conventional planning and a standalone empirical safety-stock engine. It never writes inventory or places orders. Garg’s Principle is outside this implementation.

## Installation

Extract the archive and open its top-level directory. The calculation code requires Python 3.10+ and no third-party runtime dependencies. The optional plugin needs the InvenTree, Django and DRF modules supplied by the host. This package does not install InvenTree. For offline development, run the tests directly from the source directory. To install into a dedicated InvenTree 1.7.7 test environment, use that environment’s Python interpreter:

```sh
python -m pip install --no-deps .
```

Install the same version for the web and worker processes. Enable plugin discovery and custom plugin URLs, activate ASYSIA Inventory, and configure the authorized snapshot provider described below. For an approved fresh isolated deployment, follow [the Docker test guide](integration_test/README.md). Never use the fixture provider with real inventory.

## Compatibility and package layout

The target host is InvenTree 1.7.7 on Python 3.10+. The 1.7.7 interfaces were checked against the pinned source: plugin discovery uses the `inventree_plugins` entry-point group, `UrlsMixin` reads `URLS` through `setup_urls`, custom routes are gated by the global `ENABLE_PLUGINS_URL` setting, and default DRF permissions honor `role_required = "stock.view"`. The wheel maps the source directory `optional_plugin/` to the installed import package `asysia_inventree_plugin/` and declares `asysia_inventory = asysia_inventree_plugin.asysia:AsysiaPlugin`.

The wheel contains only the two import packages and distribution metadata. The source archive includes tests and documentation but excludes `integration_test/`, credentials, keys and generated databases via `MANIFEST.in`. The offline tests use host, HTTP and ORM stand-ins; they do not execute the live InvenTree registry, authentication, permission dispatch, renderer or Django routing. Those host-path checks and live JSON readings remain beta blockers in an untested installation.

## Configuration

Set `INVENTREE_PLUGINS_ENABLED=true` in the host environment or configuration, and enable the InvenTree global setting `ENABLE_PLUGINS_URL`. Activate the plugin with slug `asysia-inventory` in the host plugin administration. Configure a server-side Django setting named `ASYSIA_AUTHORIZED_SNAPSHOT(user, part_id)`; do not store provider code, tokens or configuration values in this distribution. Keep host defaults for DRF authentication and permissions. The web and worker processes must use the same installed version and provider configuration.

## Beta installation

Use a disposable or approved test environment with a current backup and a read-only API token. Record the installed version first:

```sh
python -m pip show asysia-inventree-plugin
```

Install the approved wheel or the extracted source without dependencies:

```sh
python -m pip install --no-deps /path/to/asysia_inventree_plugin-0.1.0.dev0-py3-none-any.whl
```

Or, from the extracted source directory:

```sh
python -m pip install --no-deps .
```

Confirm discovery in the target environment:

```sh
python -c 'from importlib.metadata import distribution; d = distribution("asysia-inventree-plugin"); print(d.version); print([str(e) for e in d.entry_points if e.group == "inventree_plugins"])'
```

Apply the configuration above, then reload the host processes as required by that installation. Verify with read-only requests before enabling beta users. Do not combine pip installation with the InvenTree plugin manager for the same release.

## Rollback

The package has no database migrations and writes no inventory records. To roll back:

1. Deactivate `asysia-inventory` in the host plugin administration and reload the host so the plugin routes are unavailable.
2. Reinstall the recorded prior version with `python -m pip install --no-deps /path/to/prior-wheel.whl`. If ASYSIA was not previously installed, use `python -m pip uninstall -y asysia-inventree-plugin`.
3. Restore the prior values of `INVENTREE_PLUGINS_ENABLED`, `ENABLE_PLUGINS_URL` and `ASYSIA_AUTHORIZED_SNAPSHOT` if they were introduced for the beta.
4. Confirm the old version and entry point with the metadata command above, then repeat the read-only verification. A plugin route returning 404 is expected after deactivation.

Revoke any beta token that was exposed. Keep the backup; no database restore is needed for this package alone.

## Validation evidence

The private v0.1 suite passed 159 offline tests, including packaging, wheel, source archive and sensitive-file checks. It exercises real calculation and view code with mocked host modules, HTTP transport and stock queries. No saved live responses were available for independent comparison. No live database or container was used during this packaging review. Host authentication, permission dispatch and real JSON results remain unconfirmed.

With the fixture date fixed at 2026-12-20, seven observations of five give mean 5 and population deviation 0. Safety stock is 0, the two-day reorder point is 10, and the shortage is 10 − 8 = 2. Both handlers matched the following independent expectations.

| Date | Starting units | Receipt | Demand | Closing units |
|---|---:|---:|---:|---:|
| 2026-12-21 | 8 | 0 | 5 | 3 |
| 2026-12-22 | 3 | 0 | 5 | −2 |
| 2026-12-23 | −2 | 20 | 5 | 13 |

The first stockout is December 22. Live checks use the server’s local date. The receipt is hypothetical and independent of the draft purchase order. For observations 0 and 10 with two days of lead time, safety stock rounds up from 11.667… to 12, giving reorder point 22 and a suggested 19 units from stock 3.

The suite also covers delayed receipts, zero demand, invalid quantities and missing inputs. Supply finite nonnegative Python integers or floats for quantities. MOQ is available through the Python calculation function only. A 20-unit MOQ raises a two-unit shortage to 20 and leaves a zero shortage at zero.

## Run locally and validate packaging

Requires Python 3.10+. Calculation and functional tests use the standard library. Packaging tests use the setuptools/wheel build backend already declared in `pyproject.toml`; they build in a temporary directory and do not install dependencies or contact the network.

```bash
python3 -m unittest discover -s tests -v
```

The offline validation tool versions are recorded in `constraints-build.txt`. Use a matching approved environment with build isolation disabled to reproduce the check. Review the pins before release.

To build a wheel manually for transfer to the target environment:

```bash
python3 -m pip wheel --no-index --no-deps --no-build-isolation -w dist .
```

The packaging tests check the wheel import paths and entry point, source archive contents, Python metadata and exclusion of credentials, keys and generated databases. Do not publish these artifacts to a package index.

## Current calculation

- Conventional service-factor-based buffer: `ceil(z * population_std(daily_demand) * sqrt(lead_time_days))`
- Reorder point: `ceil(mean_daily_demand * lead_time_days + buffer)`
- Projected balances: sequential starting stock + scheduled receipts - supplied horizon demand
- First stockout: first projected balance strictly below zero
- Suggested order: `max(0, reorder_point - current_on_hand)`, rounded to integer and subject to optional MOQ

Assumptions: daily demand observations are complete and nonnegative, discrete stock, fixed lead time, no inbound PO netting in the reorder trigger, no service guarantee, no lead-time variance and no demand modeling beyond supplied forecasts.

## Feature scope and limitations

**Conventional safety stock** appears as `baseline_safety_stock` alongside the empirical estimate in `prediction/`. The standalone baseline also calculates the reorder point and suggested order quantity. It uses a fixed service factor of 1.65 in the standalone baseline, population deviation of the supplied complete daily observations and a verified fixed lead time. It does not guarantee service, model lead-time variance, net open purchase orders out of the reorder trigger, infer demand from stock changes or make any inventory or order writes. The provider owns part, location and user authorization.

**Predictive safety stock** uses the read-only engine in `asysia_inventory/predictive.py` on both plugin routes. It ranks contiguous lead-time demand windows from verified historical observations at a target cycle-service level. It preserves within-window clustering, but assumes future demand resembles the supplied history and does not model trend, seasonality, censored sales or lead-time variability. It returns no buffer below seven observations or two lead-time cycles, marks small or intermittent samples as low confidence, and can still return zero when a rare spike lies above the selected percentile. Missing history, missing lead time and invalid inputs raise `ValueError`. It is not Garg’s Principle and is not a calibrated service guarantee.

**Historical demand extraction** is opt-in and uses InvenTree 1.7.7 audit, stock, allocation and shipment records. It fails closed on gaps, redaction, ambiguous reversals, unknown event codes and uncertain location scope. It requires a trusted server-side grant certifying a complete window and exact permitted locations; an empty or unavailable window is never replaced with a zero series. See the detailed contract below before enabling it.

## Read-only REST adapter

Use an HTTPS installation root without the API suffix and a token restricted to the required read permissions.

```python
import os
from asysia_inventory.inventree_adapter import InvenTreeRESTSource

source = InvenTreeRESTSource(os.environ["INVENTREE_URL"], os.environ["INVENTREE_TOKEN"])
snapshot = source.get_part_snapshot(42)
for part in source.iter_part_snapshots():
    print(part.part_id, part.on_hand)
```

The client sends GET requests with Token authentication to `/api/part/{pk}/` and `/api/part/`. It rejects redirects, uses a 10-second socket timeout by default and limits reads to 8 MiB per response and 1,000 pages. It accepts short unpaginated part arrays (under 100 records). Paginated responses must have stable counts, ascending unique primary keys and next links preserving all filters, ordering and limit. Audit and allocation scans always require counted pages. GET requests retry HTTP 429 at most twice with delays of one and two seconds when Retry-After is absent. Single-digit delays from zero to five seconds use a one-second minimum. Other values stop the request. AuthenticationError covers HTTP 401 and 403. Catch its parent InvenTreeError for other HTTP, transport or response failures. Discard partial scans after errors. Concurrent stock changes can affect a scan.

The [InvenTree part serializer](https://github.com/inventree/InvenTree/blob/master/src/backend/InvenTree/part/serializers.py) exposes `pk` and `in_stock`. The latter maps directly to on_hand for that part, without adding variants or subtracting allocations. This aggregate cannot enforce a location filter. Verify token visibility and stock scope before use. The UTC retrieval date supplies as_of. Missing stock raises an error. Empty history and horizon tuples indicate unavailable observations and schedules. Lead time remains None. Supply verified planning inputs before calling the baseline.

## Optional plugin

`optional_plugin/asysia.py` uses the [InvenTree URLs mixin](https://docs.inventree.org/en/stable/plugins/mixins/urls/) and Django REST Framework host authentication. GET routes under `/plugin/asysia-inventory/parts/<part_id>/` are `prediction/` for the conventional-versus-empirical comparison and `projection/` for balances and first stockout. The existing authenticated routes are extended; no duplicate endpoints are added.

The host must configure a read-only Django setting callable `ASYSIA_AUTHORIZED_SNAPSHOT(user, part_id)`. Enforce part and location permissions there and return None for denied or missing parts (404). For authorized requests return `AuthorizedSnapshot(user, locations, snapshot)` from `asysia_inventory.inventree_adapter`. Pass the same active authenticated user object, a nonempty frozenset of positive location IDs (explicit None only for all-location access), and a PartSnapshot with verified demand and horizon tuples, scoped stock and fixed lead time. A bare PartSnapshot now fails with 503. Check the user’s role and exact part and location permissions before reading. Apply the same scope to every field. An absent provider yields 503. Missing or insufficient demand history, unknown lead time and a missing projection horizon yield 422. Failed reads never become a zero-demand series.

The local pyproject.toml declares the [inventree_plugins entry point](https://github.com/inventree/InvenTree/blob/master/src/backend/InvenTree/plugin/_internal/helpers.py). Package discovery, activation and [custom plugin URLs](https://github.com/inventree/InvenTree/blob/master/src/backend/InvenTree/plugin/urls.py) must be enabled on the host, including ENABLE_PLUGINS_URL. The views inherit InvenTree’s default DRF authentication and [permissions](https://github.com/inventree/InvenTree/blob/master/src/backend/InvenTree/InvenTree/permissions.py) and declare stock.view for role and OAuth scope checks. Retain the host defaults. The provider remains responsible for part access and location filtering.

Responses use DRF rendering of result dictionaries, with dates serialized as ISO strings in JSON. `prediction/` reports current inventory, the ordered daily demand observations, lead time, baseline safety stock, predictive safety stock, service level, confidence, indicators, assumptions and projected balances. `projection/` returns the same scoped inventory context with balances and first stockout. No model writes or input serializers are involved. The mocked tests exercise entry point loading via a package alias and inspect view configuration. They do not execute the host registry, authentication, permission checks, renderer or Django routing. Before deployment, pin a compatible host version and verify those behaviors and rate limits in a disposable installation. Patent specification and licensing review remain separate pending work.

### Stream A host wiring

`integration_test/history_provider.py` connects the authorized history extractor to the existing plugin provider without exposing raw audit pages. The grant callable must enforce user, part, location, lead time and retention before returning a `HistoryScope` whose snapshot has no preseeded demand. Supply a server-side factory that receives the authorized user and returns a read-only client bound to that user. Shared client instances are rejected.

```python
from integration_test.history_provider import authorized_snapshot_provider

settings.ASYSIA_AUTHORIZED_SNAPSHOT = authorized_snapshot_provider(
    grant=grant_for_user, client=read_client_factory, days=30, zone='UTC')
```

The offline Stream A test drives this wiring through paginated audit responses, a bounded HTTP 429 retry, a location-filtered grant, denial, unknown lead time and insufficient history. It asserts that denied and lead-time-failed requests perform no audit reads and that write methods are rejected.

## Verify with read-only API requests

Use an approved test part, an HTTPS installation root without a trailing slash and a token limited to read permissions. Keep the token in an environment variable; never place it in a command history, source file or distribution. All requests below are HTTP GET:

```sh
curl -sS -i -H "Authorization: Token $INVENTREE_TOKEN" -H 'Accept: application/json' \
  "$INVENTREE_URL/api/"

curl -sS -i -H "Authorization: Token $INVENTREE_TOKEN" -H 'Accept: application/json' \
  "$INVENTREE_URL/api/part/42/"

curl -sS -i -H "Authorization: Token $INVENTREE_TOKEN" -H 'Accept: application/json' \
  "$INVENTREE_URL/plugin/asysia-inventory/parts/42/prediction/"

curl -sS -i -H "Authorization: Token $INVENTREE_TOKEN" -H 'Accept: application/json' \
  "$INVENTREE_URL/plugin/asysia-inventory/parts/42/projection/"
```

Expect HTTP 200 on the API root and part detail for an authorized user, and 200 on both plugin routes when the provider returns verified history, lead time and (for projection) a horizon. Successful plugin responses include `Cache-Control: private, no-store` and ISO date strings. Expected negative results are 401/403 without authorization or role scope, 404 for a denied or mismatched part, 422 for incomplete planning inputs and 503 when the snapshot provider is absent. A missing `ENABLE_PLUGINS_URL` global setting makes the plugin path return 404. Do not issue POST, PUT, PATCH or DELETE during beta verification; the offline tests assert those methods are rejected.

The adapter example above reads only `/api/part/{pk}/` and `/api/part/`. The part serializer’s `in_stock` is the unfiltered aggregate used as `on_hand`; it does not prove location scope. Compare the read-only response with the provider’s authorized snapshot before relying on a calculation. Discard partial scans after any error and revoke the token if it is exposed.

## Historical demand from InvenTree 1.7.7

The working tree includes an opt-in historical source. The earlier v0.1 ZIP predates this module. The baseline and default REST snapshot continue to operate independently of history.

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

Repeated identical events are counted once. Conflicting identities, overlapping pages and repeated outbound stock items without intervening return evidence fail closed. A physical return permits later shipment of that item. For a true cancellation, supply the verified original audit pk in voided_events. There is no universal reversal link. Do not certify complete coverage when cancellations or partial reversals remain unresolved. Generic changes with no event code do not count and ambiguous customer, order or consumption changes block the series.

### Completeness and verification

Zero-fill gaps only after the authorized provider certifies the entire window, a counted scan completes and stock records exist in the window. An empty window is unavailable even if a part exists. A verified window containing only non-demand movements can yield all zeros. The API cannot independently prove retention or detect every concurrent edit. Use stable data and withhold the grant on gaps, redaction or uncertain scope.

Handle PermissionError as denied access, HistoryUnavailable as unavailable observations and other InvenTreeError exceptions as failed reads. Never replace failures with a zero series. The 33 historical tests use mocked API responses, including the observed stock creation shape. No authenticated live audit scan has been verified.

## Standalone predictive safety stock

The working tree includes a read-only empirical model in `asysia_inventory/predictive.py`. It accepts a PartSnapshot directly. Use the authorized history provider described above and supply a verified fixed lead time in whole days. The engine has no network or database access. The existing plugin endpoints call it and report its conventional baseline alongside the empirical safety stock.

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

SafetyStockEngine is a structural interface for separately validated strategies. Implementing Garg’s Principle requires an authoritative, versioned technical specification, input definitions and units, parameter and rounding rules, treatment of missing or intermittent demand, and reference examples with expected outputs. No patented method is implemented here.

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

Cycle service is the share of simulated days with no unmet demand or carried backorders. Unit fill counts eventual service, including backorders settled by later receipts, so it can exceed cycle service. These are synthetic, seed-dependent results, not a performance guarantee. The working tree suite passed 159 offline tests with no Docker, database, network or ERP access.
