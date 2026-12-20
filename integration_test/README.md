# ASYSIA isolated integration test

For isolated testing only. Run from this directory on the intended local Docker host. Requires Python 3.10+, Docker Engine with Compose v2 or newer and a free IPv4 loopback port 18419. Use a current Engine with localhost port isolation. Do not use a remote Docker context.

## Offline validation

```sh
python3 -B validate.py
sh -n start.sh
TEST_DB_PASSWORD=placeholder TEST_ADMIN_PASSWORD=placeholder docker compose config --quiet
```

These commands parse configuration without creating Docker resources. The placeholder credentials are for parsing only. Avoid printing rendered configuration with real secrets.

## First deployment only, after approval

```sh
sh start.sh
```

The script checks for existing project resources and port collisions, creates a private .env exclusively, builds the local plugin image, starts PostgreSQL and Redis, migrates, seeds once, collects static files and starts web, worker and proxy. The Docker build needs registry and Python build dependency access. The running backend network is internal. If interrupted, preserve .env and inspect the failed step before resuming. Never reseed a populated catalog. Use the generated TEST_ADMIN_PASSWORD for asysia_admin. Treat the environment file and container metadata as sensitive.

Only Caddy publishes a port at http://127.0.0.1:18419. Use local HTTP solely for these disposable credentials. The normal REST adapter still requires HTTPS. No external connector or production inventory is used. Runtime limits total 3904 MiB and three CPU equivalents, excluding Docker, builds and extra management processes. Check actual free RAM, disk and CPU before deployment. Swap is not counted as capacity.

## Verification after startup

Wait for the API to respond, then run the checks from this directory.

```sh
docker compose -p asysia-inventree-test -f compose.yaml ps
curl --fail --retry 12 --retry-all-errors --retry-delay 5 http://127.0.0.1:18419/api/
docker compose -p asysia-inventree-test -f compose.yaml exec -T web python src/backend/InvenTree/manage.py shell -c 'import sys; exec(sys.stdin.read())' < verify.py
```

Seeding checks entry point discovery and enables plugin URLs and the plugin. Verification checks the active configuration and real HTTP routes via Caddy. It creates temporary tokens and deletes them in a finally block. Check for leftover tokens named Integration check if interrupted. Anonymous and invalid credentials should fail, the unprivileged user should get 403 and an out-of-scope assembly should return 404. The command streams the current verifier into the existing test container. It checks full numerical responses, dates and unchanged aggregate stock. Mutation attempts target both plugin endpoints and should return 405 for the admin.

The fixture has eight resistors, a draft PO for 20 and a three-board build with two resistors per board. The test-only WSGI provider permits only the fixture admin and component. It reads stock from InvenTree. Seven observations of five units, two days of lead time and a day-three receipt of 20 are synthetic inputs independent of the draft orders. Expect a reorder point of 10, suggested quantity 2, balances 3, −2 and 13, and first stockout on day two. This does not test real demand extraction, supplier lead times, order netting or production authorization.

## Deployment references

Adapted from the [1.7.7 Compose template](https://github.com/inventree/InvenTree/blob/1.7.7/contrib/container/docker-compose.yml), [Docker installation guide](https://docs.inventree.org/en/stable/start/docker_install/) and [Invoke tasks](https://github.com/inventree/InvenTree/blob/1.7.7/tasks.py). The derived image installs the local entry point once. The fresh database uses invoke migrate and invoke static separately to avoid runtime dependency installation. No core source patches are required. The auxiliary images track major tags. This is a disposable test setup with no production backup or TLS configuration.

## Step 3.36 controlled historical demand scenario

Prepared for the existing seeded 1.7.7 test project. **Do not run before explicit approval.** Run from the repository root with an authorized local Docker context. No restart, image rebuild, migration, bootstrap script or container file copy is needed. The runner streams this checkout's baseline, adapter, history and fixture into a separate Django shell process. It never uses the production plugin provider.

```sh
python3 -B integration_test/run_demand.py apply-336
python3 -B integration_test/run_demand.py verify
```

The first command is write-capable. The second requires an existing fixture and sets its PostgreSQL transaction read-only. The runner selects one running web and database container with the expected Compose project and service labels, verifies the web image tag and compares the database network address with the connected PostgreSQL server. The fixture checks the database name, user, host, port and original ASY-315-C seed marker. It uses a transaction-scoped advisory lock for application. A repeat application validates existing data without reseeding. An incomplete or conflicting fixture fails rather than repairing or deleting records.

The new part ASY-336-C uses separate locations, a dedicated supplier/customer and PO-0336 and SO-0336. The opening lot starts at 100. Receive 50 via PurchaseOrder.receive_line_item, split and move 20 to secondary, then ship 15 and 10 from separate whole lots. Run check_can_complete followed by the official complete_sales_order_shipment task synchronously for each shipment. Remove five from the main lot with take_stock. Validate 100 main, 20 secondary and 120 total. The original seed stock is never consumed.

The fixture part's creation date D anchors a repeatable synthetic window. Shipment business dates are D−2 and D−1. Audit timestamps remain untouched. This deliberately backdates shipments relative to seeding. The controlled 30-day grant is limited to this fixture. The extractor reads the padded audit window for order matches. The verifier checks the presence of the other event types separately because same-day events fall outside the completed days. Offline tests also put every movement inside the window to exercise classification.

Expect 28 zero days followed by 15 and 10. Only the main location contributes demand. Four calculations reuse the same authorized pages, including an in-memory void of the second audit event yielding 15. No physical return or reversal is created. Permissions are tested through Django REST Framework views with anonymous and forced test identities and a denied host grant. Network authentication, TLS and token issuance are outside this check.

All fixture assertions run before commit. Failures abort the transaction. Normal InvenTree signals, caches and background notifications can have effects beyond a database rollback. Use only a quiet isolated environment. If any check fails, inspect the error before further action. No cleanup or reset is automatic.

### Step 3.51 request limits

The [1.7.7 audit view](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/audit/api.py) inherits the [default throttle settings](https://github.com/inventree/InvenTree/blob/1.7.7/src/backend/InvenTree/InvenTree/settings.py). With debug disabled, the default authenticated rate is 60 requests per second. DRF's [UserRateThrottle](https://github.com/encode/django-rest-framework/blob/3.18.3/rest_framework/throttling.py) shares a cache key across views for the same user. The in-process requests still run the view throttles. A database rollback does not clear a shared cache. The specific rate and other traffic during the failed run were not recorded.

Previously, N audit rows generated 5N audit requests and eight allocation requests as the admin. The fixture now uses the adapter's 100-row page size and reuses successful admin pages by full URL within one verification only. It still runs authorization and location filtering for each calculation. Expect two admin requests when both datasets fit on one page, plus four independent anonymous and denied-user checks. The runner reports configured rates and request attempts. Multi-page behavior is checked offline.

Only fixture GETs retry HTTP 429. There are at most two retries per GET and five seconds of cumulative sleep across all probes and pages. Retry-After accepts seconds or an HTTP date. Missing or malformed values use one then two seconds. If the requested wait exceeds the remaining budget, the fixture fails immediately instead of retrying early while holding the transaction open. No account change, cache flush, throttle override or transaction replay occurs. After a failure, review the error and wait for the stated cooldown before any separately approved rerun.
