import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from stepik_mcp import client as sc
from stepik_mcp.client import StepikClient, StepikError


class _FakeResponse:
    def __init__(self, payload, read_error=None):
        self._payload = payload
        self._read_error = read_error

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        if self._read_error is not None:
            raise self._read_error
        return json.dumps(self._payload).encode()


class ClientRetryTests(unittest.TestCase):
    def setUp(self):
        self.cli = StepikClient("id", "secret", base_url="https://stepik.test")
        self.cli._token = "tok"
        self.cli._expires_at = 9999999999.0

    def test_get_retries_on_read_timeout_and_succeeds(self):
        responses = [
            _FakeResponse({}, read_error=TimeoutError("The read operation timed out")),
            _FakeResponse({"users": [{"id": 1}]}),
        ]
        with patch.object(sc, "RETRY_BACKOFF", 0.0), patch("urllib.request.urlopen", side_effect=responses) as mocked:
            result = self.cli.get("stepics/1")
        self.assertEqual(result, {"users": [{"id": 1}]})
        self.assertEqual(mocked.call_count, 2)

    def test_get_retries_on_transient_http_error(self):
        err_502 = urllib.error.HTTPError("https://stepik.test/api/x", 502, "Bad Gateway", {}, io.BytesIO(b""))
        responses = [err_502, _FakeResponse({"ok": True})]
        with patch.object(sc, "RETRY_BACKOFF", 0.0), patch("urllib.request.urlopen", side_effect=responses) as mocked:
            result = self.cli.get("x")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(mocked.call_count, 2)

    def test_get_raises_stepik_error_after_exhausting_retries(self):
        err = TimeoutError("The read operation timed out")
        with (
            patch.object(sc, "RETRIES", 3),
            patch.object(sc, "RETRY_BACKOFF", 0.0),
            patch("urllib.request.urlopen", side_effect=[err, err, err]) as mocked,
        ):
            with self.assertRaises(StepikError) as ctx:
                self.cli.get("stepics/1")
        self.assertEqual(mocked.call_count, 3)
        self.assertIn("timed out", str(ctx.exception))

    def test_post_does_not_retry_on_timeout(self):
        with (
            patch.object(sc, "RETRIES", 3),
            patch.object(sc, "RETRY_BACKOFF", 0.0),
            patch("urllib.request.urlopen", side_effect=TimeoutError("The read operation timed out")) as mocked,
        ):
            with self.assertRaises(StepikError) as ctx:
                self.cli.post("step-sources", {"stepSource": {}})
        self.assertEqual(mocked.call_count, 1)
        self.assertIn("проверь состояние", str(ctx.exception))

    def test_fetch_token_retries_on_timeout(self):
        self.cli._token = None
        self.cli._expires_at = 0.0
        responses = [
            TimeoutError("The read operation timed out"),
            _FakeResponse({"access_token": "fresh", "expires_in": 3600}),
        ]
        with patch.object(sc, "RETRY_BACKOFF", 0.0), patch("urllib.request.urlopen", side_effect=responses) as mocked:
            tok = self.cli.token()
        self.assertEqual(tok, "fresh")
        self.assertEqual(mocked.call_count, 2)


if __name__ == "__main__":
    unittest.main()
