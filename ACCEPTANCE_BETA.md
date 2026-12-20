# ASYSIA InvenTree beta release readiness

**Decision for beta/merge** — Ready for controlled read-only verification. Hold release until the host checks below pass and the build inputs are approved.

## Offline evidence

The initial run discovered 228 cases with four failures and eight skips. The merged suite runs 214 cases with **213 passed, zero failed and one skipped**. Extracting a shared plugin fixture eliminated 28 duplicate executions of 14 tests. The suite adds 14 cases including the split between assumptions and coverage. All supported pending checks now run. The API has no defined inventory coverage metric, units or zero-demand convention, so that single check stays pending.

Reproduce from the repository root with CPython 3.12.3 and the existing tools in `constraints-build.txt`.

```sh
python3 -m compileall -q asysia_inventory optional_plugin integration_test tests
PIP_NO_INDEX=1 python3 -m unittest discover -s tests -v
git diff --check
```

The packaging tests build a wheel and source archive in a temporary directory, check the plugin entry point and module layout, and check for sensitive file names. An additional offline build using setuptools.build_meta with SOURCE_DATE_EPOCH=1704067200 and PYTHONHASHSEED=0 produced identical wheels from the checkout and extracted source archive. Both wheels passed ZIP integrity checks. The rebuilt wheel imported the core prediction module, authorization class and plugin package in isolation. Loading the view itself needs the real host or test stubs. Run the full suite from the checkout because the archive deliberately omits integration fixtures.

Wheel SHA-256 for this environment is `fef621cc6d4fcbf476edc5532223596963c6bbcda7e29c7ab4f526c6254e438a`. The build constraints record the offline toolchain only. Isolated builds still use the project backend range. The existing 1.7.7 image reference is a tag. Obtain and verify an approved immutable digest and review build tool versions and hashes separately before release. No image, host or dependency installation was changed.

## Merged contract and migration

Both routes use host DRF authentication, permissions and stock.view. Only GET is dispatched. Configure the trusted server-side callable `ASYSIA_AUTHORIZED_SNAPSHOT(user, part_id)` to return `AuthorizedSnapshot(user, locations, snapshot)` from `asysia_inventory.inventree_adapter`. A bare PartSnapshot now yields 503. Recheck access on every request. Use the same user object and exact positive integer part ID. Bind a nonempty frozenset of positive location IDs, reserving explicit None for verified access to every location. The host must authorize the part, stock, audit, shipments and allocations and scope every field, including stock and receipts. The plugin cannot infer the provenance of an aggregate. Never use global in_stock for restricted users.

The example in `integration_test/history_provider.py` requires a factory via `client=read_client_factory` that accepts the authorized user and supplies a least-privilege client. A shared client instance is rejected. Supply complete audit coverage, verified void IDs, and a dated PartSnapshot with an empty history tuple to the history extractor. The resulting history and scheduled periods must be tuples.

Prediction requires at least max(7, 2 × lead time in days) complete observations. Invalid or insufficient history and missing lead time yield 422. Projection also requires a supplied schedule. Prediction includes scoped stock, dates, daily demand, lead time, sample and window counts, conventional and empirical estimates, projected balances, confidence, indicators and assumptions. Projection returns part, as-of date, stock, lead time, history length, balances, first stockout and assumptions. The standalone baseline supplies reorder and suggested quantity calculations.

## Security review

| Finding | Offline disposition |
|---|---|
| 1. Voided returns | Voided events cannot clear outstanding dispatches. A repeated outbound item without a valid return stops extraction. |
| 2. Snapshot authorization | Active authenticated user, identity binding, exact part and location grant checked. Real grant policy and scoped totals require host evidence. |
| 3. Throttling | Each GET has at most three attempts. Missing Retry-After uses 1 then 2 seconds. Single digits 0 through 5 use at least 1 second. Larger, malformed or date-form headers stop retries. |
| 4. Pagination | Strict ascending PKs, stable counted pages, exact filters, next origin, path, limit, ordering and offsets. History still sorts events by timestamp and PK. Short bare part lists lack independent counts. Offset scans can miss concurrent changes. Discard partial scans and reconcile against a stable reference. |
| 5. Malformed providers | Invalid grants fail closed. Provider errors return sanitized responses. Invalid planning values yield 422. |
| 6–7. Numerical bounds | Baseline rejects invalid sequences, dates and overflow. Scaled RMS avoids squaring large raw errors. |
| 8. Read-only boundary | Fixed HTTPS GET routes, redirects blocked, role and provider checks, no new stock or PO writes in the diff. Host credentials and server-side behavior remain unverified. |
| 9. InvenTree 1.7.7 | Offline stubs cannot validate real registry, routing, authentication, permissions or rendering. Live gate remains open. |
| 10. Dates and suppliers | Audit padding, local time conversion, dataset dates, supplier lead values and simulated receipt dates checked. |
| 11. Reproducibility | Matching offline wheels and pinned reference tools. Image digest and release environment verification remain open. |

## Controlled live verification after separate authorization

1. Use an already prepared, isolated InvenTree 1.7.7 host. Confirm the approved package hash, plugin registration, slug, URL settings, stock.view enforcement and reviewed provider. Stop if setup changes are needed. Do not run seed, fixture, token-creation or integration verification scripts. In particular, verify.py sends mutation probes.
2. Select existing test parts with known complete history, schedule and lead time, a denied part, and an insufficient-history example. Obtain approved read-only identities for allowed, denied-role and restricted-location checks. Confirm no write grants. Record independent scoped totals, daily quantities, opening stock and existing PO state for a quiet interval.
3. Use the HTTPS GET examples in README with the approved host and part IDs. Disable redirects and keep tokens out of logs. Check /api/ and /api/part/{id}/ for the allowed identity. Request both /plugin/asysia-inventory/parts/{id}/prediction/ and /plugin/asysia-inventory/parts/{id}/projection/. Expect 200 JSON, ISO dates and private, no-store. Reconcile both stock estimates, balances, first stockout, scope and sample lengths against independent calculations.
4. Repeat both plugin GETs without credentials, with invalid credentials and with a denied role or OAuth scope. Expect 401 or 403 and no inventory data. Expect 404 for a provider-denied part or location and 422 for genuinely insufficient history or missing projection schedule. Compare two different location grants on the same part. Confirm no cross-user data and no audit reads for denied requests.
5. Inspect approved read logs for only the expected routes. Verify counted audit and allocation pages on a multi-page part, ordering=pk support, filter preservation, timezone-aware timestamps, allocation linkage, returns and verified voids. Reconcile counts and totals. Stop on truncation, changed scope, ambiguous timestamps, unexpected status or any write. Do not force throttling.
6. Recheck stock, PO state and audit evidence with approved reads. Record redacted statuses, counts, timing, host version and discrepancies. Require host-owner review before release. No POST, PUT, PATCH, DELETE, database access or deployment belongs in this check.
