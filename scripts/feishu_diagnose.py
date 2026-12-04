#!/usr/bin/env python3
"""Lightweight read-only connection diagnosis; never infer business write access."""
import datetime
import json
import os
from pathlib import Path
import urllib.error
import urllib.request

FEISHU_API = 'https://open.feishu.cn/open-apis'
CONFIG_KEYS = ('FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_APP_TOKEN', 'FEISHU_TABLE_ID')


def req(method, path, token, payload=None):
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(FEISHU_API + path, headers=headers, method=method,
        data=json.dumps(payload).encode('utf-8') if payload is not None else None)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
        return result if isinstance(result, dict) else {'code': 'invalid_response'}
    except urllib.error.HTTPError as exc:
        try:
            body = json.load(exc)
        except (ValueError, OSError):
            body = {}
        return {'code': body.get('code', exc.code) if isinstance(body, dict) else exc.code,
                'http_status': exc.code}
    except (OSError, ValueError):
        # Do not publish exception strings containing request URLs or credentials.
        return {'code': 'network_or_invalid_response'}


def step_result(result):
    if not isinstance(result, dict):
        return {'code': 'invalid_response', 'ok': False}
    summary = {'code': result.get('code', 'invalid_response'), 'ok': result.get('code') == 0}
    if 'http_status' in result:
        summary['http_status'] = result['http_status']
    return summary


def diagnose(request=None, environ=None):
    request = req if request is None else request
    environ = os.environ if environ is None else environ
    values = {key: environ.get(key, '').strip() for key in CONFIG_KEYS}
    diag = {'run_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'status': 'failed', 'env': {key + '_set': bool(value) for key, value in values.items()},
        'steps': {}, 'business_writes': 0, 'write_access': 'not_tested',
        'scope': 'lightweight_connection_check_not_full_snapshot'}
    if not all(values.values()):
        diag['steps']['configuration'] = {'code': 'incomplete_config', 'ok': False}
        return diag
    expected = environ.get('FEISHU_EXPECTED_APP_ID', '').strip()
    if expected and expected != values['FEISHU_APP_ID']:
        diag['steps']['configuration'] = {'code': 'app_id_mismatch', 'ok': False}
        return diag
    diag['steps']['configuration'] = {'code': 0, 'ok': True}

    # The sole POST is authentication with the configured, real credential.
    auth = request('POST', '/auth/v3/tenant_access_token/internal', None,
        {'app_id': values['FEISHU_APP_ID'], 'app_secret': values['FEISHU_APP_SECRET']})
    token = auth.get('tenant_access_token') if isinstance(auth, dict) and auth.get('code') == 0 else None
    auth_summary = step_result(auth)
    auth_summary['ok'] = bool(token)
    if auth_summary['code'] == 0 and not token:
        auth_summary['code'] = 'missing_token'
    diag['steps']['tenant_token'] = auth_summary
    if not token:
        if auth_summary['code'] == 21001:
            diag['hint'] = 'Authentication was rejected. Check organization, app status and platform logs; this code alone does not identify an IP restriction.'
        return diag

    base = '/bitable/v1/apps/' + values['FEISHU_APP_TOKEN']
    table = base + '/tables/' + values['FEISHU_TABLE_ID']
    for name, path in [('list_tables', base + '/tables?page_size=100'),
                       ('list_fields', table + '/fields?page_size=100'),
                       ('list_records', table + '/records?page_size=1')]:
        result = request('GET', path, token)
        summary = step_result(result)
        data = result.get('data', {}) if isinstance(result, dict) else {}
        if summary['ok']:
            if not isinstance(data, dict) or not isinstance(data.get('items'), list):
                summary.update(code='invalid_data', ok=False)
            else:
                summary['items_on_page'] = len(data['items'])
                summary['has_more'] = bool(data.get('has_more'))
                if name == 'list_records' and isinstance(data.get('total'), int):
                    summary['record_count_reported'] = data['total']
        # No raw response, names, identifiers, record fields or token are published.
        diag['steps'][name] = summary
    if all(step['ok'] for step in diag['steps'].values()):
        diag['status'] = 'ok'
    return diag


def main():
    diag = diagnose()
    path = Path(__file__).resolve().parents[1] / 'reports' / 'feishu_diag.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(diag, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(diag, ensure_ascii=False, indent=2))
    return 0 if diag['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
