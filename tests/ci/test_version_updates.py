"""Public offline CI tests for lightweight GitHub Releases version check."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from personai.admin import management, updates
from personai.agent.api import ApiProblem


def _fake_response(status_code: int, payload: object = None) -> Mock:
    resp = Mock(spec=httpx.Response)
    resp.status_code = status_code
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    else:
        resp.json.return_value = payload
    return resp


class VersionUpdatesTests(unittest.TestCase):
    def setUp(self) -> None:
        updates.reset_cache()

    def tearDown(self) -> None:
        updates.reset_cache()

    def test_semver_comparison_handles_prerelease_and_invalid_tags(self) -> None:
        self.assertTrue(updates.is_newer_version('0.3.0', 'v0.3.1'))
        self.assertTrue(updates.is_newer_version('0.3.0', '0.4.0'))
        self.assertTrue(updates.is_newer_version('0.3.1-rc.1', '0.3.1'))
        self.assertFalse(updates.is_newer_version('0.3.1', '0.3.1-rc.1'))
        self.assertFalse(updates.is_newer_version('0.3.0', 'v0.3.0'))
        self.assertFalse(updates.is_newer_version('0.3.0', '0.2.9'))
        self.assertFalse(updates.is_newer_version('0.3.0', 'not-a-version'))

    def test_validate_release_url_only_allows_official_github_releases(self) -> None:
        ok = updates.validate_release_url('https://github.com/kurumi-three/anon_agentBot/releases/tag/v0.3.1')
        self.assertEqual(ok, 'https://github.com/kurumi-three/anon_agentBot/releases/tag/v0.3.1')

        for bad in (
            'http://github.com/kurumi-three/anon_agentBot/releases',
            'https://evil.example/kurumi-three/anon_agentBot/releases',
            'https://github.com/other/repo/releases/tag/v1.0.0',
            'https://github.com/kurumi-three/anon_agentBot/releases/../../other/repo',
            'https://user:pass@github.com/kurumi-three/anon_agentBot/releases',
            'javascript:alert(1)',
        ):
            with self.assertRaises(ValueError, msg=bad):
                updates.validate_release_url(bad)

    def test_check_respects_disabled_setting_caches_and_sanitizes_html_url(self) -> None:
        with patch.object(updates, 'load_app_config', return_value={'updates': {'checkEnabled': False}}), patch.object(
            updates, '_fetch_latest_release', side_effect=AssertionError('must not call network when disabled')
        ):
            disabled = updates.check_latest_release(force=False)
        self.assertEqual(disabled['status'], 'disabled')
        self.assertFalse(disabled['hasUpdate'])

        # Force check runs even when auto check is off, and sanitizes an untrusted html_url.
        fake = _fake_response(
            200,
            {
                'tag_name': 'v0.3.2',
                'name': 'PersonAI v0.3.2',
                'html_url': 'https://evil.example/download.exe',
                'published_at': '2026-12-07T08:00:00Z',
                'body': '新增工作台主画布减法与轻量版本提示。',
            },
        )
        with patch.object(updates, 'load_app_config', return_value={'updates': {'checkEnabled': True}}), patch.object(
            updates, 'current_version', return_value='0.3.0'
        ), patch.object(updates, '_fetch_latest_release', return_value=fake) as mock_fetch:
            first = updates.check_latest_release(force=True)
            second = updates.check_latest_release(force=False)

        self.assertEqual(mock_fetch.call_count, 1)
        self.assertEqual(first['status'], 'update_available')
        self.assertTrue(first['hasUpdate'])
        self.assertEqual(first['latestVersion'], '0.3.2')
        self.assertEqual(first['releaseUrl'], updates.releases_page_url())
        self.assertEqual(second['latestVersion'], '0.3.2')

    def test_check_degrades_gracefully_on_404_and_network_error(self) -> None:
        with patch.object(updates, 'load_app_config', return_value={}), patch.object(
            updates, '_fetch_latest_release', return_value=_fake_response(404, {})
        ):
            missing = updates.check_latest_release(force=True)
        self.assertEqual(missing['status'], 'no_release')
        self.assertFalse(missing['hasUpdate'])

        with patch.object(updates, 'load_app_config', return_value={}), patch.object(
            updates, '_fetch_latest_release', side_effect=httpx.ConnectTimeout('timed out')
        ):
            failed = updates.check_latest_release(force=True)
        self.assertEqual(failed['status'], 'error')
        self.assertIn('超时', failed['message'])

    def test_admin_routes_check_and_guard_open_release_loopback(self) -> None:
        app = FastAPI()
        from fastapi import APIRouter
        from fastapi.responses import JSONResponse

        @app.exception_handler(ApiProblem)
        def _handle_problem(_req, exc: ApiProblem):
            return JSONResponse(status_code=exc.status_code, content={'ok': False, 'error': {'code': exc.code, 'message': exc.message}})

        router = APIRouter(prefix='/api/v1/admin')

        def success(_req, data):
            return {'ok': True, 'data': data}

        def operation(fn, *args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ValueError as exc:
                raise ApiProblem(422, 'invalid_request', str(exc)) from None

        management.register(router, success, operation, lambda x: x)
        app.include_router(router)
        client = TestClient(app)

        snap = client.get('/api/v1/admin/version')
        self.assertEqual(snap.status_code, 200)
        self.assertEqual(snap.json()['data']['status'], 'idle')

        with patch.object(updates, 'webbrowser') as mock_browser:
            mock_browser.open.return_value = True
            opened = client.post(
                '/api/v1/admin/version/open-release',
                json={'url': 'https://github.com/kurumi-three/anon_agentBot/releases/tag/v0.3.1'},
            )
            self.assertEqual(opened.status_code, 200)
            mock_browser.open.assert_called_once()

            rejected_url = client.post(
                '/api/v1/admin/version/open-release',
                json={'url': 'https://evil.example/phish'},
            )
            self.assertEqual(rejected_url.status_code, 422)

            rejected_remote = client.post(
                '/api/v1/admin/version/open-release',
                headers={'x-forwarded-for': '203.0.113.10'},
                json={'url': 'https://github.com/kurumi-three/anon_agentBot/releases'},
            )
            self.assertEqual(rejected_remote.status_code, 403)


if __name__ == '__main__':
    unittest.main()
