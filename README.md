# ASYSIA Inventory Intelligence for InvenTree

**v0.1.0-beta.1** · InvenTree 1.7.7 · Python 3.10+ · MIT

Compare two safety-stock estimates for a part and see when its projected balance first goes negative. ASYSIA reads the inventory and demand history that your site authorizes for the requesting user. It never changes stock, creates purchase orders or submits replenishment decisions.

## Try the Public Beta

Interested in testing ASYSIA with your InvenTree installation?

Read the [Beta Testing Guide](docs/BETA_TESTING.md) for installation, configuration, API testing, and feedback instructions.

**Version:** 0.1.0b1 · **Status:** Public Beta

| GET route | What it returns |
|---|---|
| `/plugin/asysia-inventory/parts/{id}/prediction/` | Scoped stock, daily observations, conventional and empirical safety stock, confidence indicators, assumptions and balances |
| `/plugin/asysia-inventory/parts/{id}/projection/` | Scoped stock, lead time, history length, scheduled balances, first stockout date and assumptions |

**Before enabling the routes**, configure a trusted server-side snapshot provider. Each site owns its authorization policy, stock scope, lead-time evidence and data-quality checks. A missing provider returns HTTP 503. The package has no default account, credentials or automatic access to inventory.

## Example

A part has 120 units on hand and 30 complete observation days. Demand was zero for 28 days, then 15 and 10 units. With an illustrative two-day lead and a 95% cycle-service target, the prediction response includes these fields.

```json
{
  "on_hand": 120,
  "history_days": 30,
  "positive_demand_days": 2,
  "lead_time_days": 2,
  "window_count": 29,
  "service_level": 0.95,
  "baseline_safety_stock": 8,
  "predictive_safety_stock": 14,
  "confidence": "low"
}
```

Only two days had demand, so the empirical estimate is sensitive to individual shipments. At the observed mean of 25/30 units per day with zero scheduled receipts, the projected closing balances are 119.166667 and 118.333333. The example lead is an assumption, not measured supplier performance.

## Compatibility and package layout

The target host is **InvenTree 1.7.7** with its own supported Python, Django and Django REST Framework environment. The wheel declares no additional runtime dependencies. The host supplies plugin discovery, authentication, permissions, routing and response rendering. The calendar calculations need IANA timezone data on the host.

- Distribution `asysia-inventree-plugin` uses Python version identifier `0.1.0b1` for this beta.
- `asysia_inventree_plugin` contains the host plugin. The `inventree_plugins` entry point is `asysia_inventory = asysia_inventree_plugin.asysia:AsysiaPlugin`.
- `asysia_inventory` contains the calculation engine, read adapters and provider factory. The core can run independently of Django.

## Beta installation

Use an approved wheel and verify its SHA-256 against a trusted release checksum. In the Python environment used by InvenTree, record any previous version and install the same wheel on all web and worker processes.

```bash
python -m pip show asysia-inventree-plugin
python -m pip install --no-index --no-deps /path/to/asysia_inventree_plugin-0.1.0b1-py3-none-any.whl
python -m pip check
python -c 'from importlib.metadata import distribution; d = distribution("asysia-inventree-plugin"); print(d.version, list(d.entry_points))'
```

A first installation will have no previous version. The wheel needs no source checkout, build tools or database migrations. Use one installation mechanism per environment.

## Configuration

1. Enable plugin discovery with `INVENTREE_PLUGINS_ENABLED=true`. Keep the host's default DRF authentication and role and scope checks. Review the impact of the host-wide `ENABLE_PLUGINS_URL` setting on all installed plugins.
2. Configure `ASYSIA_AUTHORIZED_SNAPSHOT` as a callable in the host's Django settings. Use one of the contracts below.
3. Enable custom plugin URLs and activate **ASYSIA Inventory Intelligence** (slug `asysia-inventory`). Reload the affected processes using your site's normal procedure.
4. Verify allowed and denied reads before granting beta access. See the [InvenTree plugin guide](https://docs.inventree.org/en/stable/plugins/develop/) and [URL mixin reference](https://docs.inventree.org/en/stable/plugins/mixins/urls/).

### Supply an authorized snapshot

The following settings example assumes your site supplies a `planning_policy` module. Replace that import with your own read-only integration. Do not query stock or history before authorizing the user, part and locations.

```python
from asysia_inventory.inventree_adapter import AuthorizedSnapshot
from my_site import planning_policy

def ASYSIA_AUTHORIZED_SNAPSHOT(user, part_id):
    locations = planning_policy.authorized_locations(user, part_id)
    if not locations:
        return None
    scope = frozenset(locations)
    snapshot = planning_policy.read_scoped_snapshot(user, part_id, scope)
    if snapshot is None:
        return None
    return AuthorizedSnapshot(user=user, locations=scope, snapshot=snapshot)
```

Return the same authenticated, active user object. Use exact positive integer location IDs and include only permitted sublocations. The contract reserves `locations=None` for independently authorized access to every location. The example deliberately denies an absent scope. Never use a global stock aggregate for a restricted user. Apply identical authorization to stock, history, receipts and forecasts. Recheck access for every request.

Construct `asysia_inventory.inventree_adapter.PartSnapshot` with these fields.

| Field | Required meaning |
|---|---|
| `part_id`, `as_of` | Exact requested positive integer ID and exclusive end date of completed history in the business timezone |
| `on_hand` | Finite nonnegative stock in the authorized locations |
| `historical_daily_demand` | Oldest-first tuple of complete consecutive daily quantities, including observed zero days |
| `scheduled_horizon` | Tuple of `asysia_inventory.InventoryPeriod(day, demand, scheduled_receipts)` with unique increasing dates on or after `as_of` |
| `lead_time_days` | Verified positive whole days. The optional `lead_time_assumption` is a short public note visible to the caller. Never include secrets. |

Use Python dates and finite nonnegative integer or float quantities. Prediction requires at least seven days and two complete lead-time cycles. Projection also requires a nonempty horizon. Prediction without a schedule projects one lead time at mean demand with zero receipts.

### Derive history from authorized reads

Sites with complete audit coverage can use the installed factory instead of supplying precomputed daily quantities.

```python
from asysia_inventory.history_provider import authorized_snapshot_provider
from my_site.planning_policy import grant_history, read_client_for_user

ASYSIA_AUTHORIZED_SNAPSHOT = authorized_snapshot_provider(
    grant=grant_history, client=read_client_for_user,
    days=30, mode="shipment", zone="UTC",
)
```

`grant_history(user, part_id)` must return `None` on denial or a trusted `asysia_inventory.history.HistoryScope` containing a scoped snapshot with empty demand tuple, the first complete local date, authorized locations and any verified voided event IDs. Certify the full 30, 90 or 180 days. Authorize audit access and, in shipment mode, allocation and shipment access before granting a read.

`read_client_for_user(user)` must return a user-bound read client such as `InvenTreeRESTSource` from `asysia_inventory.inventree_adapter`. Use HTTPS, least-privilege credentials and a server-side secret store. Verify ascending unique primary keys, stable pagination counts, timezone-aware timestamps and exact part linkage. Host APIs may expose rows outside the final location scope. Withhold the grant unless all underlying reads are authorized. Supply a precomputed scoped snapshot if the source cannot meet this contract.

## Verify with read-only API requests

Use the approved host and a permitted part. These examples assume a protected curl configuration file containing authentication headers. Keep credentials out of command history and logs.

```bash
curl --disable --config "$AUTH_CONFIG" --fail-with-body --request GET \
  "$INVENTREE_URL/plugin/asysia-inventory/parts/$PART_ID/prediction/"
curl --disable --config "$AUTH_CONFIG" --fail-with-body --request GET \
  "$INVENTREE_URL/plugin/asysia-inventory/parts/$PART_ID/projection/"
```

Expect HTTP 200 and `Cache-Control: private, no-store`. Reconcile scoped stock and quantities independently. Repeat with anonymous and restricted identities and an unauthorized part. Check that inventory and order state are unchanged.

| Status | Meaning |
|---|---|
| 401 / 403 | Host authentication, role or scope denial. The views require `stock.view`. |
| 404 | Unknown or denied part or location, or an inactive route |
| 405 | Unsupported method |
| 422 | Insufficient or invalid planning inputs, unavailable history or missing projection schedule |
| 503 | Missing or invalid provider, failed source read or unexpected backend failure |

## Feature scope and limitations

The conventional method uses the normal service quantile, population standard deviation and square root of lead time. The empirical method ranks overlapping lead-time demand sums and rounds the excess over mean lead-time demand up to whole units. Cycle service is a target, not a guarantee or a fill rate.

- Shipment demand counts gross outbound quantities. Transfers, adjustments and receipts are excluded. Physical returns do not reduce gross demand. Manufacturing consumption is a separate mode.
- The model assumes a fixed lead time and representative history. It cannot infer lost sales, trends, seasonality or actual future deliveries.
- Scheduled receipts precede demand in each period. A stockout means a strictly negative closing balance.
- The provider must establish retention, completeness and authorization. Failed reads never become zero-demand observations. Treat response history and server logs as sensitive.

The repository includes [method notes](docs/methods.md) and [release notes](CHANGELOG.md). Run `python3 -m unittest discover -s tests -v` from a development checkout with setuptools, wheel and venv available. The release archives omit the test environment.

## Rollback

Deactivate the plugin and restore the prior wheel or run `python -m pip uninstall asysia-inventree-plugin` in the same environment. Restore the prior provider and plugin settings without disabling other plugins. Reload affected processes and verify route access.

## License and attribution

Copyright © 2026 Dinesh Kumar Garg. Distributed under the [MIT License](LICENSE). ASYSIA is an independent plugin for [InvenTree](https://inventree.org/). The host and its dependencies retain their respective licenses.
