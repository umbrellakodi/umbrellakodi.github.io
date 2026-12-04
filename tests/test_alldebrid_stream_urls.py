"""Exercise the actual playback predicates without requiring Kodi to be installed."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ('matrix', 'nexus', 'omega', 'piers')


class AllDebridPlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.implementations = []
        for channel in CHANNELS:
            path = ROOT / channel / 'plugin.video.umbrella/resources/lib/modules/sources.py'
            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source)
            helper = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                          and node.name == '_is_alldebrid_stream_url')
            namespace = {'urlsplit': urlsplit}
            exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), 'exec'), namespace)
            guards = [node for node in ast.walk(tree) if isinstance(node, ast.If)
                      and '_is_alldebrid_stream_url' in ast.unparse(node.test)]
            cls.implementations.append((channel, namespace['_is_alldebrid_stream_url'],
                                        [compile(ast.Expression(node.test), str(path), 'eval')
                                         for node in guards], source))

    def assert_helper(self, urls, expected):
        for channel, helper, _, _ in self.implementations:
            for url in urls:
                with self.subTest(channel=channel, url=url):
                    self.assertIs(helper(url), expected)

    def assert_blocked(self, urls, expected):
        for channel, helper, guards, _ in self.implementations:
            for index, guard in enumerate(guards):
                for url in urls:
                    with self.subTest(channel=channel, guard=index, url=url):
                        namespace = {'self': SimpleNamespace(url=url),
                                     'video_extensions': ['.mkv', '.mp4'],
                                     '_is_alldebrid_stream_url': helper}
                        self.assertIs(eval(guard, namespace), expected)

    def test_recognizes_extensionless_cdn_links(self):
        self.assert_helper(['https://cdn.debrid.it/dl/opaque-token',
                            'http://cdn.debrid.it/dl/opaque-token',
                            'https://CDN.DEBRID.IT:443/dl/opaque-token',
                            'https://cdn.debrid.it/dl/opaque-token|User-Agent=Kodi'], True)

    def test_rejects_lookalike_hostnames(self):
        self.assert_helper(['https://cdn.debrid.it.evil.example/dl/token',
                            'https://notdebrid.it/dl/token',
                            'https://cdn.debrid.it@evil.example/dl/token',
                            'https://evil.example/dl/debrid.it/token',
                            'https://evil.example/dl/token?host=cdn.debrid.it'], False)

    def test_rejects_empty_malformed_and_unsupported_urls(self):
        self.assert_helper([None, '', 'https://[invalid/dl/token',
                            'ftp://cdn.debrid.it/dl/token',
                            'file://cdn.debrid.it/dl/token',
                            'https://cdn.debrid.it', 'https://cdn.debrid.it/'], False)

    def test_all_three_playback_guards_are_covered_in_each_channel(self):
        for channel, _, guards, _ in self.implementations:
            with self.subTest(channel=channel):
                self.assertEqual(len(guards), 3)

    def test_actual_guards_accept_extensionless_alldebrid(self):
        self.assert_blocked(['https://cdn.debrid.it/dl/opaque-token',
                             'https://cdn.debrid.it/dl/opaque-token|User-Agent=Kodi'], False)

    def test_actual_guards_keep_rejecting_unrecognized_extensionless_urls(self):
        self.assert_blocked(['https://unknown.example/dl/opaque-token',
                             'https://cdn.debrid.it.evil.example/dl/token',
                             'https://cdn.debrid.it@evil.example/dl/token'], True)

    def test_actual_guards_preserve_existing_supported_urls(self):
        self.assert_blocked(['https://video.example/movie.mkv',
                             'https://video.example/movie.mp4',
                             'https://example.plex.direct:32400/library/parts/1',
                             'https://cdn.torbox.example/dl/token',
                             'https://tb-cdn.example/dl/token',
                             'plugin://plugin.video.composite_for_plex/play'], False)

    def test_complete_source_modules_compile(self):
        for channel, _, _, source in self.implementations:
            with self.subTest(channel=channel):
                compile(source, channel + '/sources.py', 'exec')


if __name__ == '__main__':
    unittest.main()
