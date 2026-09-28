"""Marketplace integrity, stale review and offline install regression tests."""
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock

from personai.plugins import marketplace as market
from personai.plugins.manager import PluginManager
from personai.plugins.package import PluginError, inspect_package


class MarketplaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = PluginManager(self.root / 'plugins')
        self.addCleanup(self.manager.shutdown)
        for p in (patch.object(market, 'get_personai_dir', return_value=self.root),
                  patch('personai.plugins.manager.get_plugin_manager', return_value=self.manager),
                  patch('personai.plugins.manager._invalidate')):
            p.start()
            self.addCleanup(p.stop)
        manifest, files, _ = inspect_package(market.get_app_root() / 'examples/plugins/text-utils')
        manifest.update(id='remote-test', name='远程测试插件')
        self.manifest = manifest
        files['plugin.json'] = json.dumps(manifest).encode()
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        self.package = data.getvalue()
        self.row = {**{key: manifest[key] for key in ('id', 'name', 'version', 'description', 'permissions')},
                    'author': 'Test', 'category': '文本', 'format': market.FORMAT,
                    'downloadUrl': 'https://example.com/plugin.zip',
                    'sha256': hashlib.sha256(self.package).hexdigest()}

    def catalog_bytes(self, row=None):
        return json.dumps({'schemaVersion': 1, 'plugins': [row or self.row]}).encode()

    def refresh_remote(self):
        market.set_source('https://example.com/plugins.json', market.snapshot()['revision'])
        with patch.object(market, '_download', return_value=self.catalog_bytes()):
            market.refresh()
        return market.snapshot()['revision']

    def test_browse_and_builtin_install_are_offline_and_disabled(self):
        with patch.object(market, '_download', side_effect=AssertionError('no network')):
            snapshot = market.snapshot()
            result = market.install('text-utils', snapshot['revision'])
        self.assertFalse(result['plugin']['enabled'])
        self.assertEqual(self.manager.list_plugins()[0]['id'], 'text-utils')

    def test_remote_install_requires_correct_hash_and_manifest(self):
        revision = self.refresh_remote()
        with patch.object(market, '_download', return_value=b'changed'):
            with self.assertRaisesRegex(PluginError, 'SHA-256'):
                market.install('remote-test', revision)
        self.assertEqual(self.manager.list_plugins(), [])
        with patch.object(market, '_download', return_value=self.package):
            installed = market.install('remote-test', revision)
        self.assertFalse(installed['plugin']['enabled'])

    def test_permission_mismatch_refused(self):
        self.row['permissions'] = []
        revision = self.refresh_remote()
        with patch.object(market, '_download', return_value=self.package):
            with self.assertRaisesRegex(PluginError, '权限'):
                market.install('remote-test', revision)
        self.assertEqual(self.manager.list_plugins(), [])

    def test_stale_review_and_cancel_do_not_install(self):
        previous = market.snapshot()['revision']
        revision = self.refresh_remote()
        with self.assertRaisesRegex(ValueError, '目录已更新'):
            market.install('text-utils', previous)
        with self.assertRaisesRegex(PluginError, '取消'):
            market.install('text-utils', revision, lambda: True)
        self.assertEqual(self.manager.list_plugins(), [])

    def test_refresh_failure_preserves_cached_catalog(self):
        self.refresh_remote()
        previous = market.snapshot()
        with patch.object(market, '_download', side_effect=PluginError('offline')):
            with self.assertRaises(PluginError):
                market.refresh()
        self.assertEqual(market.snapshot(), previous)

    def test_source_change_during_download_cannot_overwrite_new_source(self):
        self.refresh_remote()
        def download(*args):
            market.set_source('https://example.org/other.json', market.snapshot()['revision'])
            return self.catalog_bytes()
        with patch.object(market, '_download', side_effect=download):
            with self.assertRaisesRegex(ValueError, '发生变化'):
                market.refresh()
        self.assertEqual(market.snapshot()['source'], 'https://example.org/other.json')
        self.assertEqual(len(market.snapshot()['items']), 1)

    def test_incompatible_protocol_is_visible_but_not_installable(self):
        self.row['format'] = 'maibot'
        revision = self.refresh_remote()
        remote = market.snapshot()['items'][1]
        self.assertFalse(remote['compatible'])
        with patch.object(market, '_download', side_effect=AssertionError('no download')):
            with self.assertRaisesRegex(ValueError, '不兼容'):
                market.install('remote-test', revision)

    def test_catalog_validation_and_https_only(self):
        for change in ({'id': '../escape'}, {'downloadUrl': 'http://example.com/a.zip'},
                       {'downloadUrl': 'https://user:secret@example.com/a.zip'},
                       {'sha256': 'x'}, {'permissions': 'all'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                market.parse_catalog(self.catalog_bytes({**self.row, **change}))
        with self.assertRaises(ValueError):
            market.parse_catalog(json.dumps({'schemaVersion': 1, 'plugins': [self.row, self.row]}).encode())
        with self.assertRaises(ValueError):
            market.parse_catalog(b'x' * (market.MAX_CATALOG_BYTES + 1))

    def test_download_is_bounded_cancellable_and_does_not_send_admin_auth(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.geturl.return_value = 'https://example.com/plugin.zip'
        response.read1.side_effect = [b'12345', b'']
        opener = Mock()
        opener.open.return_value = response
        with patch.object(market, 'build_opener', return_value=opener):
            with self.assertRaisesRegex(PluginError, '大小限制'):
                market._download('https://example.com/plugin.zip', 4)
            response.read1.reset_mock()
            with self.assertRaisesRegex(PluginError, '取消'):
                market._download('https://example.com/plugin.zip', 4, lambda: True)
            response.read1.assert_not_called()
            response.read1.side_effect = [b'ok', b'']
            self.assertEqual(market._download('https://example.com/plugin.zip', 4), b'ok')
        request = opener.open.call_args.args[0]
        self.assertNotIn('Authorization', dict(request.header_items()))
        with self.assertRaises(ValueError):
            market._HTTPSRedirect().redirect_request(request, None, 302, '', {}, 'http://example.com/plugin.zip')


if __name__ == '__main__':
    unittest.main()
