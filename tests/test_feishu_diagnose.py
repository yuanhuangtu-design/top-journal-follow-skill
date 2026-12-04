import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from feishu_diagnose import diagnose


CONFIG = {'FEISHU_APP_ID': 'test-app-private', 'FEISHU_APP_SECRET': 'test-secret-private',
          'FEISHU_APP_TOKEN': 'test-base-private', 'FEISHU_TABLE_ID': 'test-table-private'}


class ReadOnlyDiagnosisTests(unittest.TestCase):
    def test_success_is_read_only_and_output_contains_no_private_payload(self):
        calls = []

        def request(method, path, token, payload=None):
            calls.append((method, path))
            if path == '/auth/v3/tenant_access_token/internal':
                self.assertEqual(payload, {'app_id': CONFIG['FEISHU_APP_ID'],
                                          'app_secret': CONFIG['FEISHU_APP_SECRET']})
                return {'code': 0, 'tenant_access_token': 'access-token-private'}
            self.assertEqual(method, 'GET', 'Diagnosis must not issue business writes')
            self.assertEqual(token, 'access-token-private')
            return {'code': 0, 'data': {'total': 12, 'has_more': True,
                'items': [{'table_id': 'table-id-private', 'name': 'notes-private',
                           'fields': {'Title': 'paper-private'}}]}}

        result = diagnose(request, CONFIG)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['write_access'], 'not_tested')
        self.assertEqual(result['steps']['list_records']['record_count_reported'], 12)
        self.assertEqual(sum(method == 'POST' for method, _ in calls), 1)
        encoded = json.dumps(result)
        for value in [*CONFIG.values(), 'access-token-private', 'table-id-private',
                      'notes-private', 'paper-private']:
            self.assertNotIn(value, encoded)

    def test_auth_rejection_stops_and_does_not_claim_ip_cause(self):
        calls = []

        def request(method, path, token, payload=None):
            calls.append(path)
            return {'code': 21001, 'msg': 'Access denied by access control policy'}

        result = diagnose(request, CONFIG)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['steps']['tenant_token']['code'], 21001)
        self.assertEqual(calls, ['/auth/v3/tenant_access_token/internal'])
        self.assertEqual(result['write_access'], 'not_tested')
        self.assertNotIn('fake_secret_probe', result['steps'])

    def test_document_permission_failure_is_not_successful_connection(self):
        def request(method, path, token, payload=None):
            if path == '/auth/v3/tenant_access_token/internal':
                return {'code': 0, 'tenant_access_token': 'token'}
            return {'code': 1254302, 'msg': 'Permission denied', 'http_status': 403}

        result = diagnose(request, CONFIG)
        self.assertTrue(result['steps']['tenant_token']['ok'])
        self.assertFalse(result['steps']['list_records']['ok'])
        self.assertEqual(result['status'], 'failed')

    def test_invalid_configuration_never_sends_credentials(self):
        def forbidden(*args):
            self.fail('Invalid configuration must stop before any network request')

        self.assertEqual(diagnose(forbidden, {})['status'], 'failed')
        mismatch = {**CONFIG, 'FEISHU_EXPECTED_APP_ID': 'different-app'}
        result = diagnose(forbidden, mismatch)
        self.assertEqual(result['steps']['configuration']['code'], 'app_id_mismatch')


if __name__ == '__main__':
    unittest.main()
