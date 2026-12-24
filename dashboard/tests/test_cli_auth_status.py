"""验证 run_cli 登录错误指引与私人只读 /api/review/auth-status 接口。"""

import http.client
import json
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from dashboard import server


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["hithink-finance"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class RunCliAuthGuidanceTests(unittest.TestCase):
    def setUp(self) -> None:
        server._CACHE.clear()

    def test_auth_refresh_uncertain_returns_readable_relogin_guidance(self) -> None:
        err_json = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "AUTH_REFRESH_UNCERTAIN",
                    "message": "Refresh uncertain with secret-refresh-token-123",
                },
            }
        )
        with patch.object(server.subprocess, "run", return_value=_completed(1, stderr=err_json)):
            with self.assertRaises(RuntimeError) as ctx:
                server.run_cli(["market", "snapshot", "--thscodes", "600519.SH"])

        msg = str(ctx.exception)
        self.assertIn("重新登录", msg)
        self.assertIn("hithink-finance auth login", msg)
        self.assertNotIn("secret-refresh-token-123", msg)

    def test_auth_login_required_returns_readable_relogin_guidance(self) -> None:
        err_json = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "AUTH_LOGIN_REQUIRED",
                    "message": "This OAuth session has ended.",
                },
            }
        )
        with patch.object(server.subprocess, "run", return_value=_completed(1, stdout=err_json)):
            with self.assertRaises(RuntimeError) as ctx:
                server.run_cli(["market", "calendar"])

        msg = str(ctx.exception)
        self.assertIn("重新登录", msg)
        self.assertIn("hithink-finance auth login", msg)

    def test_other_cli_error_keeps_original_message(self) -> None:
        err_json = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "INVALID_PARAMS",
                    "message": "参数错误",
                },
            }
        )
        with patch.object(server.subprocess, "run", return_value=_completed(1, stdout=err_json)):
            with self.assertRaises(RuntimeError) as ctx:
                server.run_cli(["market", "calendar"])

        self.assertEqual(str(ctx.exception), "参数错误")


class AuthStatusEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        self.addCleanup(self.httpd.server_close)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)

    def _request(
        self,
        method: str = "GET",
        path: str = "/api/review/auth-status",
        *,
        private: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=3)
        headers: dict[str, str] = {}
        if private:
            headers["X-Dashboard-View"] = "private"
        if extra_headers:
            headers.update(extra_headers)
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, body

    def test_requires_private_view_and_blocks_cross_site_and_post(self) -> None:
        with patch.object(server.subprocess, "run") as mock_run:
            status_no_header, _ = self._request(private=False)
            status_cross_site, _ = self._request(
                private=True,
                extra_headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
            )
            status_post, _ = self._request(method="POST", private=True)

        self.assertEqual(status_no_header, 403)
        self.assertEqual(status_cross_site, 403)
        self.assertEqual(status_post, 404)
        mock_run.assert_not_called()

    def test_connected_status_only_returns_allowed_fields_and_short_timeout(self) -> None:
        cli_stdout = json.dumps(
            {
                "ok": True,
                "data": {
                    "connected": True,
                    "active_method": "oauth",
                    "pending": {"expires_at": 1999999999999},
                    "token": "secret-token-should-never-leak",
                    "access_token": "secret-access-token",
                    "refresh_token": "secret-refresh-token",
                    "credentials": {"oauth": {"state": "available"}},
                    "storage": {"path": "/Users/demo/.hithink-finance/auth"},
                },
            }
        )
        with patch.object(server.subprocess, "run", return_value=_completed(0, stdout=cli_stdout)) as mock_run:
            status, body = self._request(
                path="/api/review/auth-status?token=query-secret-token",
                extra_headers={"Authorization": "Bearer header-secret-token"},
            )

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(
            body["data"],
            {"connected": True, "pending": True, "active_method": "oauth"},
        )
        self.assertEqual(set(body["data"].keys()), {"connected", "pending", "active_method"})
        serialized = json.dumps(body, ensure_ascii=False)
        for secret in (
            "secret-token-should-never-leak",
            "secret-access-token",
            "secret-refresh-token",
            "query-secret-token",
            "header-secret-token",
            ".hithink-finance",
        ):
            self.assertNotIn(secret, serialized)

        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        kwargs = mock_run.call_args.kwargs
        self.assertEqual(cmd, ["hithink-finance", "auth", "status", "--format", "json"])
        self.assertNotIn("login", cmd)
        self.assertFalse(kwargs["shell"])
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["timeout"], server.AUTH_STATUS_TIMEOUT)
        self.assertLessEqual(kwargs["timeout"], 5)
        self.assertNotIn("env", kwargs)

    def test_disconnected_exit_code_3_is_handled_as_valid_status(self) -> None:
        cli_stdout = json.dumps(
            {
                "ok": True,
                "data": {
                    "connected": False,
                    "active_method": "oauth",
                    "pending": None,
                },
            }
        )
        with patch.object(server.subprocess, "run", return_value=_completed(3, stdout=cli_stdout)):
            status, body = self._request()

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(
            body["data"],
            {"connected": False, "pending": False, "active_method": "oauth"},
        )

    def test_timeout_and_error_never_leak_credentials(self) -> None:
        with patch.object(
            server.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["hithink-finance", "auth", "status"], timeout=5),
        ):
            status_timeout, body_timeout = self._request()

        self.assertEqual(status_timeout, 502)
        self.assertFalse(body_timeout["ok"])
        self.assertIn("超时", body_timeout["error"])

        secret_stderr = "fatal: bearer sk-live-secret-999999"
        with patch.object(server.subprocess, "run", return_value=_completed(1, stderr=secret_stderr)):
            status_err, body_err = self._request()

        self.assertEqual(status_err, 502)
        self.assertFalse(body_err["ok"])
        self.assertNotIn("sk-live-secret-999999", json.dumps(body_err, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
