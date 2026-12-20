# ASYSIA Beta Acceptance (Stream B)

Scope: offline, read-only acceptance criteria for existing interfaces in this worktree (`beta/tests`, commit baseline `cd60d3e` context). No live DB/Docker. No production implementation changes.

## Existing interface (contract)

Authenticated read-only plugin endpoint (Django/DRF host, InvenTree UrlsMixin):
- `GET /plugin/asysia-inventory/parts/<part_id>/prediction/`
- `GET /plugin/asysia-inventory/parts/<part_id>/projection/`

Auth/permissions (host-enforced):
- Uses host DRF authentication/permission defaults; view declares `role_required = "stock.view"`.
- Host must provide `settings.ASYSIA_AUTHORIZED_SNAPSHOT(user, part_id)` callable.
- Provider returns `None` (or mismatched part) => 404 (no leak). Missing provider => 503.

Read-only:
- Only `GET` allowed; `POST/PUT/PATCH/DELETE` => 405.
- No model writes / no order creation; handlers compute from snapshot only.

Input contract (from authorized snapshot):
- Requires `historical_daily_demand` (non-empty) and positive integer `lead_time_days`; else 422.
- Projection also requires non-empty `scheduled_horizon`; else 422.
- Invalid planning inputs/quantities => 422.

Prediction response (existing):
- `part_id` (int), `as_of` (date/ISO), `average_daily_demand`, `conventional_safety_stock`,
  `reorder_point`, `projected_balance`, `first_stockout_date`, `reorder_suggested`, `suggested_order_qty`.
- `Cache-Control: private, no-store`.

Projection response (existing):
- `part_id`, `as_of`, `projected_balance`, `first_stockout_date` only.

## Acceptance criteria covered by offline tests

- Auth/permission denial paths return 401/403 at adapter boundary; plugin provider denial returns 404; no data leak.
- Missing history / unavailable lead time / invalid quantities => explicit error (422 at plugin, ValueError/HistoryUnavailable/InvenTreeError in core).
- Unsupported mutating methods do not dispatch to computation and return 405.
- Deterministic calculations match documented synthetic fixtures (baseline + predictive engine).
- Existing response structures contain required existing fields and values.

## Pending Stream A integration (not implemented here; do not invent)

The requested beta response structure includes fields not present in the current plugin response:
- current stock / on-hand in response
- historical demand series and observation period metadata
- supplier lead time in response
- statistical predictive safety stock in response
- inventory coverage metric and explicit calculation-assumptions field

Acceptance tests for these are added as skipped/pending contract specs (`tests/test_stream_a_pending.py`) and must be enabled/updated only when Stream A defines the interface. No API behavior is assumed.
