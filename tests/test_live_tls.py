"""真实 opener 的零网络接缝，不用 mock 返回成功冒充真实取数。"""
from io import BytesIO
import importlib.util
import json
import ssl
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch
import unittest
from urllib.error import URLError
from urllib.request import HTTPSHandler


@unittest.skipUnless(importlib.util.find_spec("certifi"), "在锁定 live 依赖环境验证")
class LiveTlsTests(unittest.TestCase):
    def test_backup_actual_opener_verifies_certificates(self):
        from product.mcp.live.eastmoney_transport import http_get as em_get, ENDPOINT
        body = BytesIO(b"{}")
        body.status, body.headers = 200, {}
        opener = Mock()
        opener.open.return_value = body
        with patch("urllib.request.build_opener", return_value=opener) as build:
            self.assertEqual(em_get(ENDPOINT, params={}, timeout=15).status, 200)
        context = next(h._context for h in build.call_args.args if isinstance(h, HTTPSHandler))
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)

    def test_sec_curl_transport_verifies_and_does_not_follow_redirects(self):
        from product.mcp.live.sec_client import http_get
        import certifi
        session = Mock()

        def get(url, **kwargs):
            kwargs["content_callback"](b'{"ok": ')
            kwargs["content_callback"](b"true}")
            return Mock(status_code=200, headers={})
        session.get.side_effect = get
        with patch("product.mcp.live.sec_client._session", return_value=session):
            response = http_get("https://www.sec.gov/files/company_tickers_exchange.json", "synthetic contact@example.invalid")
        self.assertEqual((response.status, response.body), (200, b'{"ok": true}'))
        kwargs = session.get.call_args.kwargs
        self.assertEqual(kwargs["verify"], certifi.where())
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertEqual(kwargs["headers"], {"User-Agent": "synthetic contact@example.invalid"})
        session.get.side_effect = lambda url, **kw: Mock(status_code=301, headers={"Retry-After": None})
        with patch("product.mcp.live.sec_client._session", return_value=session):
            self.assertEqual(http_get("https://www.sec.gov/files/company_tickers_exchange.json", "x").body, b"")

    def test_sec_tls_failure_is_sanitized_sticky_and_not_retried(self):
        from curl_cffi.requests.exceptions import RequestException
        from product.mcp.live.sec_client import http_get, SecClient, SecTransportError
        from product.mcp.live.cache import SnapshotCache
        session = Mock()
        session.get.side_effect = RequestException("private credential", code=60)
        with patch("product.mcp.live.sec_client._session", return_value=session):
            with self.assertRaises(SecTransportError) as caught:
                http_get("https://www.sec.gov/files/company_tickers_exchange.json", "synthetic contact@example.invalid")
        with tempfile.TemporaryDirectory() as temp:
            send = Mock(side_effect=caught.exception)
            client = SecClient(SnapshotCache(Path(temp)), user_agent="synthetic contact@example.invalid", transport=send)
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "SEC_TLS_CERTIFICATE_VERIFY_FAILED"):
                    client.read_ticker_map(max_age_seconds=0)
            send.assert_called_once()
            self.assertEqual(client.events[0]["transport_error"]["category"], "TLS_CERTIFICATE_VERIFY_FAILED")
            self.assertNotIn("private credential", json.dumps(client.events))

    def test_sec_truncated_json_body_is_retried_and_never_cached(self):
        from product.mcp.live.sec_client import SecClient, Response, FetchError
        from product.mcp.live.cache import SnapshotCache
        url = "https://www.sec.gov/files/company_tickers_exchange.json"
        with tempfile.TemporaryDirectory() as temp:
            cache = SnapshotCache(Path(temp))
            send = Mock(side_effect=[Response(200, b'{"fields": ["cik", "na'), Response(200, b'{"ok": true}')])
            client = SecClient(cache, user_agent="synthetic contact@example.invalid", transport=send)
            client.sleep = lambda _: None
            record = client.fetch(url, max_age_seconds=0)
            self.assertEqual(cache.read(record), b'{"ok": true}')
            self.assertEqual(send.call_count, 2)
            self.assertEqual(client.events[0]["failure_code"], "SEC_RESPONSE_TRUNCATED")
            send = Mock(return_value=Response(200, b'{"trunc'))
            client = SecClient(SnapshotCache(Path(temp) / "b"), user_agent="synthetic contact@example.invalid",
                               transport=send)
            client.sleep = lambda _: None
            with self.assertRaisesRegex(FetchError, "SEC_RESPONSE_TRUNCATED"):
                client.fetch(url, max_age_seconds=0)
            self.assertEqual(send.call_count, 3)

    def test_sec_dropped_body_is_retried_and_oversize_is_rejected(self):
        from curl_cffi.requests.exceptions import RequestException
        from product.mcp.live.sec_client import http_get, SecClient, SecTransportError, FetchError, Response
        from product.mcp.live import sec_client
        from product.mcp.live.cache import SnapshotCache
        session = Mock()
        session.get.side_effect = RequestException("partial file", code=18)
        with patch("product.mcp.live.sec_client._session", return_value=session):
            with self.assertRaises(SecTransportError) as caught:
                http_get("https://www.sec.gov/files/company_tickers_exchange.json", "x")
        self.assertEqual(caught.exception.details["category"], "NETWORK_ERROR")
        session.get.side_effect = RequestException("SSL_connect: Connection closed abruptly", code=35)
        with patch("product.mcp.live.sec_client._session", return_value=session):
            with self.assertRaises(SecTransportError) as reset:
                http_get("https://www.sec.gov/files/company_tickers_exchange.json", "x")
        self.assertEqual(reset.exception.details["category"], "NETWORK_ERROR")
        with tempfile.TemporaryDirectory() as temp:
            send = Mock(side_effect=[caught.exception, Response(200, b"{}")])
            client = SecClient(SnapshotCache(Path(temp)), user_agent="synthetic contact@example.invalid", transport=send)
            client.sleep = lambda _: None
            client.fetch("https://www.sec.gov/files/company_tickers_exchange.json", max_age_seconds=0)
            self.assertEqual(send.call_count, 2)

        def huge(url, **kwargs):
            kwargs["content_callback"](b"x" * (sec_client.MAX_BYTES + 1))
            raise RequestException("write error", code=23)
        session.get.side_effect = huge
        with patch("product.mcp.live.sec_client._session", return_value=session):
            with self.assertRaisesRegex(FetchError, "SEC_RESPONSE_TOO_LARGE"):
                http_get("https://www.sec.gov/files/company_tickers_exchange.json", "x")
