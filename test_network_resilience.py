import contextlib
import io
import socket
import ssl
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app'))
import zy_client


def certificate_error():
    return urllib.error.URLError(
        ssl.SSLCertVerificationError(
            1, 'CERTIFICATE_VERIFY_FAILED: self-signed certificate'))


class NetworkResilienceTests(unittest.TestCase):
    def setUp(self):
        self.warned = self.enterContext(patch.object(zy_client, '_FALLBACK_WARNED', set()))
        self.generation = self.enterContext(patch.object(zy_client, '_OPENER_GENERATION', 7))

    def test_whitelisted_cert_failure_falls_back_and_warns_once(self):
        marker = object()
        verified = Mock()
        verified.open.side_effect = [certificate_error(), contextlib.nullcontext(marker)]
        fallback = Mock()
        fallback.open.return_value = contextlib.nullcontext(marker)
        request = urllib.request.Request('https://api.example.test/CloudNotes')
        with (patch.object(zy_client, '_DIRECT_OPENER', verified),
              patch.object(zy_client, '_FALLBACK_OPENER', fallback),
              self.assertLogs('zy_client', level='WARNING') as logs):
            for _ in range(2):
                with zy_client.open_request(request, fallback_host='api.example.test') as result:
                    self.assertIs(result, marker)
        self.assertEqual(fallback.open.call_count, 1)
        self.assertEqual(len(logs.records), 1)
        self.assertIn('api.example.test', logs.output[0])
        self.assertIn('CERTIFICATE_VERIFY_FAILED', logs.output[0])

    def test_non_whitelisted_host_never_falls_back(self):
        verified = Mock()
        verified.open.side_effect = certificate_error()
        fallback = Mock()
        request = urllib.request.Request('https://other.example.test/CloudNotes')
        with (patch.object(zy_client, '_DIRECT_OPENER', verified),
              patch.object(zy_client, '_FALLBACK_OPENER', fallback)):
            with self.assertRaises(urllib.error.URLError):
                zy_client.open_request(request, fallback_host='api.example.test')
        fallback.open.assert_not_called()

    def test_non_certificate_network_error_never_falls_back(self):
        verified = Mock()
        verified.open.side_effect = urllib.error.URLError('timed out')
        fallback = Mock()
        request = urllib.request.Request('https://api.example.test/CloudNotes')
        with (patch.object(zy_client, '_DIRECT_OPENER', verified),
              patch.object(zy_client, '_FALLBACK_OPENER', fallback)):
            with self.assertRaises(urllib.error.URLError):
                zy_client.open_request(request, fallback_host='api.example.test')
        fallback.open.assert_not_called()

    def test_consecutive_failures_rebuild_then_log_recovery(self):
        first, rebuilt = Mock(), Mock()
        first.close = Mock()
        factory = Mock(side_effect=[first, rebuilt])
        session = zy_client.NetworkSession(factory=factory, threshold=3, label='测试')
        self.assertIs(session.get(), first)
        output = io.StringIO()
        with patch.object(zy_client, 'reset_http_state') as reset, contextlib.redirect_stdout(output):
            self.assertFalse(session.failure(certificate_error()))
            self.assertFalse(session.failure(certificate_error()))
            factory.assert_called_once_with()
            self.assertTrue(session.failure(certificate_error()))
            factory.assert_called_with(force_login=True)
            session.success()
        reset.assert_called_once_with()
        first.close.assert_called_once_with()
        self.assertIn('已重建连接并重新登录', output.getvalue())
        self.assertIn('已恢复', output.getvalue())
        self.assertEqual(session.consecutive_failures, 0)

    def test_diagnostic_includes_bottom_cause(self):
        try:
            try:
                raise certificate_error()
            except urllib.error.URLError as exc:
                raise zy_client.ZhongYuError('网络不可达') from exc
        except zy_client.ZhongYuError as exc:
            detail = zy_client.describe_error(exc)
        self.assertIn('ZhongYuError', detail)
        self.assertIn('URLError', detail)
        self.assertIn('SSLCertVerificationError', detail)
        self.assertIn('CERTIFICATE_VERIFY_FAILED', detail)

    def test_api_client_host_is_used_for_fallback(self):
        client = zy_client.ZhongYuClient('https://API.Example.Test:8443/base', 'offline')
        response = Mock(status=200)
        response.read.return_value = b'{"ok": true}'
        with patch.object(zy_client, 'open_request', return_value=contextlib.nullcontext(response)) as open_request:
            self.assertEqual(client._request('https://api.example.test/CloudNotes'), (200, '{"ok": true}'))
        open_request.assert_called_once()
        self.assertEqual(open_request.call_args.kwargs['fallback_host'], 'api.example.test')

    def test_api_host_prefers_ipv4_without_changing_other_hosts(self):
        fake = Mock()
        info = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('203.0.113.10', 443))
        with (patch.object(zy_client, '_PREFER_IPV4_HOSTS', set()),
              patch.object(zy_client.socket, 'getaddrinfo', return_value=[info]) as resolve,
              patch.object(zy_client.socket, 'socket', return_value=fake) as create,
              patch.object(zy_client.socket, 'create_connection') as normal):
            client = zy_client.ZhongYuClient('https://API.Example.Test/base', 'offline')
            result = zy_client._create_connection(('api.example.test', 443), 15)
        self.assertIs(result, fake)
        self.assertIn(client.api_host, zy_client._PREFER_IPV4_HOSTS)
        resolve.assert_called_once_with('api.example.test', 443, socket.AF_INET, socket.SOCK_STREAM)
        create.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM, 6)
        fake.connect.assert_called_once_with(('203.0.113.10', 443))
        normal.assert_not_called()

    def test_unlisted_host_keeps_system_address_order(self):
        marker = Mock()
        with (patch.object(zy_client, '_PREFER_IPV4_HOSTS', set()),
              patch.object(zy_client.socket, 'create_connection', return_value=marker) as normal,
              patch.object(zy_client.socket, 'getaddrinfo') as resolve):
            result = zy_client._create_connection(('oss.example.test', 443), 15)
        self.assertIs(result, marker)
        normal.assert_called_once_with(('oss.example.test', 443), 15, None)
        resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
