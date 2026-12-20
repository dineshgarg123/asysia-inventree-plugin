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

## Steps 4.04 and 4.07 — Isolated ASY-336-C provider

Use this section alone after separate deployment approval. The existing project must already have the active beta plugin, its AuthorizedSnapshot contract, the original seed and the verified 3.36 fixture. Do not run start.sh, seed.py, apply-336 or verify.py for this step. The older verifier creates tokens and attempts writes.

Only the authenticated active fixture superuser `asysia_admin` may read the marked part `ASY-336-C` / `ASYSIA-336-v1`. The two named locations must resolve uniquely to distinct IDs. The grant sums exact-part in-stock rows in main (100) and secondary (20). The legacy ASY-315-C simulation remains separate. All other parts are denied.

The configured project, PostgreSQL connection identity and fresh transaction are checked. The historical reads run in a repeatable-read, read-only transaction. The existing in-process DRF fixture GETs reuse the already authenticated user via force_authenticate. They do not authenticate a second token or propagate outer token scopes. Keep this bridge confined to the isolated test admin. It validates stored timestamps against the serializer for the authorized audit rows. The 30 complete UTC days before the part creation date D include completed shipments on D−2 and D−1. The provider checks the extracted series against the known fixture. Missing evidence or drift cannot fall back to synthetic demand.

### Step 4.07 lead-time modes

Choose exactly one setting in the web process. Setting both, even if one is empty, fails with HTTP 422. There is no default. Neither shipment offsets nor the legacy scenario establish supplier performance.

- **Synthetic test mode** uses only `ASYSIA_336_TEST_LEAD_DAYS=2`. Only the literal string `2` is accepted. The fixed two days are a test input. Do not use them to evaluate supplier performance or make replenishment decisions. The historical demand, balances and permissions still come from the isolated fixture. Prediction and projection both start their assumptions with “Synthetic supplier lead time of 2 days for isolated testing only. This value does not represent observed supplier performance.”
- **Verified mode** uses only `ASYSIA_336_VERIFIED_LEAD_DAYS`. Obtain independent evidence before setting this operator attestation. The fixture records no verified lead. Supply a whole number from 1 through 15 without spaces or leading zeros. Longer leads need more than the 30 available days for two cycles.

The test override derives `ASYSIA_FIXTURE_PROJECT` from Compose’s effective project name. The provider requires exactly `asysia-inventree-test` and rejects a conflicting in-process `COMPOSE_PROJECT_NAME` in synthetic mode. A missing or wrong project denies the historical route before the transaction. This is a trusted deployment setting. The WSGI process does not inspect Docker metadata. Check the actual project label before deployment.

**Projection assumption.** From D+1 through D+lead, consume the observed arithmetic daily mean including zero days (25/30 units), with zero scheduled receipts. This is a repeatable fixture scenario anchored at D. The 50-unit historical receipt is already in stock. No future delivery is implied. Expected day i balance is 120 − i × 25/30 rounded to six places. No stockout occurs in this horizon.

### Controlled deployment commands

Run these Bash commands from the repository root on the approved local Docker host only. Confirm the local context, existing project services, running image and permissions before continuing. Use a quiet instance. Keep the checkout unchanged while mounted. Pinning the app image and production deployment are outside this check.

```bash
set -euo pipefail
test "$(git branch --show-current)" = beta/merge
cd integration_test
test -f .env
test -z "${DOCKER_HOST:-}"
docker context inspect --format '{{.Endpoints.docker.Host}}' | grep -E '^unix://'
project=asysia-inventree-test
compose=(docker compose -p "$project" -f compose.yaml)
"${compose[@]}" ps
web=$("${compose[@]}" ps -q web)
test -n "$web"
test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$web")" = "$project"
test "$(docker inspect -f '{{.Config.Image}}' "$web")" = asysia-inventree-test-local:1.7.7
"${compose[@]}" exec -T web python -B -c 'from asysia_inventory.inventree_adapter import AuthorizedSnapshot, valid_locations'
```

After confirming the existing host matches, run in the same shell. Choose one of the following two deployment blocks. Both mount three reviewed fixture files and the core package read-only under /opt/checks so the provider and prediction engine agree on the synthetic flag. Only web is recreated. No build, dependency installation, migrations, credential creation or reseeding is required. Service interruption is expected.

```bash
unset ASYSIA_336_VERIFIED_LEAD_DAYS
export ASYSIA_336_TEST_LEAD_DAYS=2
"${compose[@]}" -f compose.336-test.yaml up -d --no-deps --no-build --pull never --force-recreate web
"${compose[@]}" ps web
```

The block above enables **synthetic test mode**. For **verified mode only**, use the following block instead, with no synthetic overlay.

```bash
unset ASYSIA_336_TEST_LEAD_DAYS
read -r -p 'Verified ASY-336-C lead in whole days: ' ASYSIA_336_VERIFIED_LEAD_DAYS
[[ $ASYSIA_336_VERIFIED_LEAD_DAYS =~ ^([1-9]|1[0-5])$ ]] || exit 1
export ASYSIA_336_VERIFIED_LEAD_DAYS
"${compose[@]}" -f - up -d --no-deps --no-build --pull never --force-recreate web <<'YAML'
services:
  web:
    environment:
      ASYSIA_FIXTURE_PROJECT: "${COMPOSE_PROJECT_NAME:?Explicit Compose project required}"
      ASYSIA_336_VERIFIED_LEAD_DAYS: "${ASYSIA_336_VERIFIED_LEAD_DAYS:?Verified lead required}"
    volumes:
      - ./fixture_wsgi.py:/opt/checks/fixture_wsgi.py:ro
      - ./history_provider.py:/opt/checks/history_provider.py:ro
      - ./demand_fixture.py:/opt/checks/demand_fixture.py:ro
      - ../asysia_inventory:/opt/checks/asysia_inventory:ro
YAML
"${compose[@]}" ps web
```

### Authenticated GET-only verification

Wait for the existing proxy and web to be ready. Use the same terminal and existing disposable test tokens. Stop if credentials or the verified part IDs and creation date are unavailable. Use the previously recorded IDs for ASY-336-C and the out-of-scope ASY-315-A assembly. The verifier connects only to IPv4 loopback, follows no redirects and prompts privately for tokens. Never use production credentials. Review host authentication side effects separately if the environment forbids even token usage metadata updates.

```bash
python3 -B - <<'PY'
from datetime import date, timedelta
from getpass import getpass
from http.client import HTTPConnection
import json
import os

part = int(getpass('ASY-336-C numeric ID: '))
other = int(getpass('ASY-315-A numeric ID: '))
anchor = date.fromisoformat(getpass('ASY-336-C creation date (YYYY-MM-DD): '))
synthetic = 'ASYSIA_336_TEST_LEAD_DAYS' in os.environ
if synthetic == ('ASYSIA_336_VERIFIED_LEAD_DAYS' in os.environ):
    raise SystemExit('Select exactly one lead-time mode')
lead = int(os.environ['ASYSIA_336_TEST_LEAD_DAYS' if synthetic else 'ASYSIA_336_VERIFIED_LEAD_DAYS'])
label = ('Synthetic supplier lead time of 2 days for isolated testing only. '
         'This value does not represent observed supplier performance.')
admin = getpass('Existing asysia_admin token: ')
denied = getpass('Existing asysia_denied token: ')
if not (admin and denied and admin != denied and part > 0 and other > 0 and part != other):
    raise SystemExit('Missing or conflicting test inputs')

def check(path, token, expected):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Token ' + token
    conn = HTTPConnection('127.0.0.1', 18419, timeout=30)
    try:
        conn.request('GET', path, headers=headers)
        response = conn.getresponse()
        print(path, response.status)
        if response.status not in expected:
            raise SystemExit(f'Expected {expected}, stop and investigate')
        if response.status == 200:
            if path.startswith('/plugin/') and 'no-store' not in response.getheader('Cache-Control', ''):
                raise SystemExit('Missing no-store')
            return json.loads(response.read())
    finally:
        conn.close()

detail = f'/api/part/{part}/'
before = check(detail, admin, (200,))
if before['IPN'] != 'ASY-336-C' or before['name'] != 'ASYSIA-336-v1' or float(before['in_stock']) != 120:
    raise SystemExit('Unexpected fixture')
for route in ('prediction', 'projection'):
    path = f'/plugin/asysia-inventory/parts/{part}/{route}/'
    check(path, None, (401,))
    check(path, denied, (403,))
    check(path.replace(f'/{part}/', f'/{other}/'), admin, (404,))
    data = check(path, admin, (200,))
    expected = dict(part_id=part, as_of=anchor.isoformat(), on_hand=120, history_days=30,
                    lead_time_days=lead, first_stockout_date=None,
                    projected_balance=[[(anchor + timedelta(days=i)).isoformat(),
                                        round(120 - i * 25 / 30, 6)] for i in range(1, lead + 1)])
    if route == 'prediction':
        expected['historical_daily_demand'] = [0] * 28 + [15, 10]
        if lead == 2:
            expected.update(baseline_safety_stock=8, predictive_safety_stock=14)
        print('Safety stocks', data['baseline_safety_stock'], data['predictive_safety_stock'])
    for key, value in expected.items():
        if key not in data or data[key] != value:
            raise SystemExit(f'Check failed for {key}')
    if not data['assumptions']:
        raise SystemExit('Missing assumptions')
    if synthetic and (lead != 2 or data['assumptions'][0] != label):
        raise SystemExit('Synthetic lead disclosure missing or incorrect')
    if not synthetic and any('synthetic' in text.lower() for text in data['assumptions']):
        raise SystemExit('Unexpected synthetic mode')
    print(data['assumptions'][0])
if float(check(detail, admin, (200,))['in_stock']) != 120:
    raise SystemExit('Stock changed')
print('Both routes passed. Gross demand 25, stock 120.')
PY
```

Confirm unchanged per-location and order state against the independent fixture evidence. Record redacted statuses, lead and whether it was synthetic or independently verified. Stop on any unexpected status, scope, timestamp, pagination or balance. A 503 may indicate a source failure, unsupported ordering or database mismatch. Do not reset the fixture. The authorization and GET-only method tests in the offline suite avoid live mutation probes.

To restore the original web image configuration after approval, use the same shell without the override. This assumes the original deployment used only compose.yaml and the original local image is unchanged.

```bash
"${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate web
"${compose[@]}" ps web
```

## Step 4.31 — Diagnose an authorized prediction 503

The following procedure is for the existing Step 4.07 synthetic deployment only, after separate approval. It recreates web twice if rolled back. Keep the existing checkout and image unchanged during the check. Stop if the deployment uses a different project, image, lead mode or additional overrides. Do not use the setup scripts, verify.py, apply-336 or any credential-creation command.

### Trace the failure

The admin request enters Prediction._snapshot, then fixture_wsgi.scenario. Both part 2 and part 5 take the historical branch if neither is the legacy part. Project, PostgreSQL, autocommit and nesting checks precede the fresh repeatable-read, read-only transaction. Its first commands set the transaction characteristics and check database identity. The grant then looks up the requested marked fixture. A 404 for part 2 with the same admin makes a persistent transaction or database guard failure less likely. Nested transactions and disabled autocommit deny access with 404. SQL errors and an identity guard exception can yield 503.

Only the matched part proceeds to the lead and location checks. The provider factory verifies grant identity and constructs a user-bound local GET client. Audit reads resolve the internal DRF routes and check stored timestamps against the serializer. The extractor reads allocations, checks linkage and validates the series. Invalid planning values or history normally give 422. Scope denial gives 404. Successful extraction produces an AuthorizedSnapshot containing a PartSnapshot. The plugin checks both exact classes before prediction.

| Response detail | Server-side check |
|---|---|
| Inventory source unavailable | Inspect the adapter exception. Reversed rows from either endpoint reproduce 503 offline. Check ascending PK support, counts and unchanged next-link filters. An allocation failure includes _completed_allocations in its traceback. Never sort away or ignore a failed completeness check. |
| Snapshot provider unavailable | Look for a missing callable or an unexpected exception. Check SQL, fixture guard, location lookup, incompatible PartSnapshot constructor, DRF imports and resolution, internal GET status, throttle exhaustion or timestamp lookup. The fixture wraps non-200 internal responses in RuntimeError. |
| Invalid snapshot provider response | Check module origins and class identity for both packages. Identically named classes from separate module loads can fail exact type checks. |
| Inventory source authentication failed | Check the source AuthenticationError and identity binding. Keep permissions unchanged. |

### Controlled diagnostic deployment

From the repository root in Bash, confirm the approved local Docker context and the exact running Step 4.07 web service. Inspect the displayed mounts before proceeding. The original overlay does not include optional_plugin. The diagnostic overlay mounts it under the installed entry point's import name on the image's existing /opt/checks Python path.

```bash
set -euo pipefail
test "$(git branch --show-current)" = beta/merge
test -z "$(git status --porcelain)"
test -z "${DOCKER_HOST:-}"
docker context inspect --format '{{.Endpoints.docker.Host}}' | grep -E '^unix://'
cd integration_test
test -f .env
project=asysia-inventree-test
base=(docker compose -p "$project" -f compose.yaml -f compose.336-test.yaml)
diag=("${base[@]}" -f compose.431-diagnostics.yaml)
web=$("${base[@]}" ps -q web)
test -n "$web"
test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$web")" = "$project"
test "$(docker inspect -f '{{.Config.Image}}' "$web")" = asysia-inventree-test-local:1.7.7
test "$(docker inspect -f '{{.Image}}' "$web")" = "$(docker image inspect -f '{{.Id}}' asysia-inventree-test-local:1.7.7)"
docker inspect -f '{{range .Mounts}}{{println .Source .Destination .RW}}{{end}}' "$web"
"${base[@]}" exec -T web python -B -c 'import os,sys; e=os.environ; sys.exit(0 if e.get("ASYSIA_FIXTURE_PROJECT")=="asysia-inventree-test" and e.get("ASYSIA_336_TEST_LEAD_DAYS")=="2" and "ASYSIA_336_VERIFIED_LEAD_DAYS" not in e else 1)'
"${diag[@]}" config --quiet
```

Continue in the same shell after confirming the mounts. Stop if the import paths differ from the expected read-only mounts.

```bash
"${diag[@]}" up -d --no-deps --no-build --pull never --force-recreate web
"${diag[@]}" ps web
"${diag[@]}" exec -T web python -B - <<'PY'
from importlib.util import find_spec
from pathlib import Path
for module in ('asysia_inventree_plugin.asysia', 'asysia_inventory.inventree_adapter',
               'fixture_wsgi', 'history_provider', 'demand_fixture'):
    path = Path(find_spec(module).origin).resolve()
    print(module, path)
    if path != Path('/opt/checks', *module.split('.')).with_suffix('.py'):
        raise SystemExit('Unexpected module origin')
PY
```

Wait for web readiness. Use the already authorized isolated admin token at the private terminal prompt. The probe makes one GET to the loopback proxy without redirects. Keep traceback output local. Backend exception messages can contain sensitive data. Redact any excerpt before sharing.

```bash
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
python3 -B - <<'PY'
from getpass import getpass
from http.client import HTTPConnection
import json
token = getpass('Existing isolated admin token: ')
if not token:
    raise SystemExit('Existing token required')
conn = HTTPConnection('127.0.0.1', 18419, timeout=30)
try:
    conn.request('GET', '/plugin/asysia-inventory/parts/5/prediction/',
                 headers={'Authorization': 'Token ' + token, 'Accept': 'application/json'})
    response = conn.getresponse()
    print('HTTP', response.status)
    if response.status == 503 and 'application/json' in response.getheader('Content-Type', ''):
        print(json.loads(response.read()).get('detail'))
finally:
    conn.close()
PY
"${diag[@]}" logs --since "$since" --no-color web
```

If no log appears, check the host logging destination for asysia_inventree_plugin.asysia at ERROR level and confirm that the request reached this web instance. Keep DEBUG disabled. A 200 warrants the full Step 4.07 GET-only verification before declaring recovery.

After approval, return to the original synthetic configuration in the same shell. This removes only the diagnostic override.

```bash
"${base[@]}" up -d --no-deps --no-build --pull never --force-recreate web
"${base[@]}" ps web
```

## Step 4.36 — Historical audit identity and ordering

The previous fixture passed the host's serialized order through unchanged. Requesting `ordering=pk` alone did not guarantee ascending rows. The strict scan compares each key to the preceding key across page boundaries. The old exception at history.py line 169 identifies the audit scan, but cannot distinguish malformed keys, duplicates and descending keys. An offline reproduction with valid descending keys on separate pages produced that traceback before the fix.

The local read adapter derives a request-local list view from the resolved DRF class and preserves its initialization options and action mapping. It applies `order_by('pk')` to the filtered queryset before the host paginator slices it. This applies to both audit and allocation reads. There is no per-page sorting, renumbering or deduplication. Unexpected route wrappers fail closed. The external REST adapter still requires strictly increasing positive integer IDs. Timestamp reconstruction checks identity before the database lookup. The history layer still uses event time and shipment business dates.

### Controlled verification on the existing Step 4.31 instance

After separate approval, run the Step 4.31 preflight from this clean checkout in Bash. Use the same terminal in integration_test with the base and diag arrays defined. Confirm that the diagnostic overlay is already active and the image and read-only mounts match. Stop on any discrepancy. These instructions assume the synthetic two-day configuration and the previously recorded part ID 5.

To classify the original host order before recreating web, make one GET with the existing isolated admin token. Enter the independently recorded creation date D. This uses the same audit filters, padded UTC window and part as the fixture. The probe prints classifications only. A single complete page can confirm the original host ordering for this request. A partial page or a different result cannot establish what the earlier WSGI request saw.

```bash
python3 -B - <<'PY'
from datetime import date, timedelta
from getpass import getpass
from http.client import HTTPConnection
import json
from urllib.parse import urlencode

anchor = date.fromisoformat(getpass('Part 5 creation date (YYYY-MM-DD): '))
token = getpass('Existing isolated admin token: ')
if not token:
    raise SystemExit('Existing token required')
params = dict(limit=100, offset=0, model_type='part.part', model_id=5,
              include_children='true', min_date=anchor - timedelta(days=32),
              max_date=anchor + timedelta(days=1), ordering='pk')
conn = HTTPConnection('127.0.0.1', 18419, timeout=30)
try:
    conn.request('GET', '/api/audit/?' + urlencode(params),
                 headers={'Authorization': 'Token ' + token, 'Accept': 'application/json'})
    response = conn.getresponse()
    if response.status != 200:
        raise SystemExit(f'Unexpected HTTP {response.status}')
    page = json.loads(response.read())
finally:
    conn.close()
keys = [row.get('pk') for row in page['results']]
if not keys or page['next'] is not None or len(keys) != page['count']:
    raise SystemExit('No complete single-page evidence')
if any(type(key) is not int or key <= 0 for key in keys):
    raise SystemExit('Missing or invalid identity. Stop and investigate.')
if len(set(keys)) != len(keys):
    raise SystemExit('Duplicate identity. Stop and investigate.')
print('Descending step detected' if keys != sorted(keys) else 'Already ascending')
PY
```

The fixture and core package are already mounted read-only. Recreate only web to refresh the Python process and file mounts. Do not rebuild, reseed or run verify.py.

```bash
"${diag[@]}" config --quiet
"${diag[@]}" up -d --no-deps --no-build --pull never --force-recreate web
"${diag[@]}" ps web
"${diag[@]}" exec -T web python -B -c 'from demand_fixture import _ordered_fixture_view; from asysia_inventory.inventree_adapter import _record_pk'
export ASYSIA_336_TEST_LEAD_DAYS=2
unset ASYSIA_336_VERIFIED_LEAD_DAYS
```

Wait for web readiness and run the Step 4.07 authenticated GET-only verifier using part 5 and denied assembly 2. Require 401 anonymous, 403 restricted, 404 out of scope and 200 on both authorized routes. Expect 120 on hand, 28 zero days then 15 and 10, gross 25, safety stocks 8 and 14, balances 119.166667 and 118.333333, no stockout and the synthetic disclosure. Confirm unchanged location and order evidence. On failure stop and inspect the Step 4.31 redacted diagnostics locally. A missing, invalid, duplicate or unordered key must still block the response. Do not disable the wrapper or pagination checks.
