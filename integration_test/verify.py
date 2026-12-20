"""Run via manage.py shell inside web. Use ephemeral test API credentials."""
from datetime import timedelta
from django.utils.timezone import localdate
from http.client import HTTPConnection
import json

from django.contrib.auth import get_user_model
from django.db import connection
from part.models import Part
from plugin.models import PluginConfig
from users.models import ApiToken

if connection.settings_dict['NAME'] != 'asysia_test' or connection.settings_dict['HOST'] != 'db':
    raise RuntimeError('Unexpected database')
PluginConfig.objects.get(key='asysia-inventory', active=True)
pk = Part.objects.get(IPN='ASY-315-C').pk
other = Part.objects.get(IPN='ASY-315-A').pk
base = f'/plugin/asysia-inventory/parts/{pk}/'
prediction = base + 'prediction/'
detail = f'/api/part/{pk}/'


def check(path, expected, token=None, method='GET'):
    headers = {'Host': '127.0.0.1:18419', 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Token ' + token
    client = HTTPConnection('proxy', 80, timeout=15)
    try:
        client.request(method, path, headers=headers)
        response = client.getresponse()
        print(method, path, response.status)
        if response.status not in expected:
            raise RuntimeError(f'Expected {expected}, got {response.status}')
        if response.status == 200:
            return json.loads(response.read())
    finally:
        client.close()


tokens = []
try:
    for name in ('asysia_admin', 'asysia_denied'):
        user = get_user_model().objects.get(username=name)
        tokens.append(ApiToken.objects.create(user=user, name='Integration check', token_version=2))
    admin, denied = [item.token for item in tokens]
    today = localdate()
    dates = [(today + timedelta(days=i)).isoformat() for i in (1, 2, 3)]
    expected = {
        'part_id': pk, 'as_of': today.isoformat(),
        'projected_balance': [[dates[0], 3], [dates[1], -2], [dates[2], 13]],
        'first_stockout_date': dates[1],
    }
    if float(check(detail, (200,), admin)['in_stock']) != 8:
        raise RuntimeError('Unexpected starting inventory')
    check(detail, (401, 403), 'invalid')
    for path in (prediction, base + 'projection/'):
        check(path, (401, 403))
        check(path, (401, 403), 'invalid')
        check(path, (403,), denied)
        check(path.replace(f'/{pk}/', f'/{other}/'), (404,), admin)
        for verb in ('POST', 'PUT', 'PATCH', 'DELETE'):
            check(path, (405,), admin, verb)
        actual = check(path, (200,), admin)
        if path == prediction:
            required = dict(expected, on_hand=8, lead_time_days=2, history_days=7,
                            baseline_safety_stock=0, predictive_safety_stock=0)
            for key, value in required.items():
                if actual.get(key) != value:
                    raise RuntimeError(f'{path} expected {key}={value!r}, received {actual.get(key)!r}')
            if actual.get('confidence') not in ('low', 'moderate'):
                raise RuntimeError(f'{path} unexpected confidence {actual.get("confidence")!r}')
            if not actual.get('assumptions'):
                raise RuntimeError('missing assumptions')
        else:
            required = dict(expected, on_hand=8, lead_time_days=2, history_days=7)
            for key, value in required.items():
                if actual.get(key) != value:
                    raise RuntimeError(f'{path} expected {key}={value!r}, received {actual.get(key)!r}')
        print(path, json.dumps(actual, sort_keys=True))
    if float(check(detail, (200,), admin)['in_stock']) != 8:
        raise RuntimeError('Inventory changed during verification')
    print('ASYSIA checks passed')
finally:
    for item in tokens:
        item.delete()
