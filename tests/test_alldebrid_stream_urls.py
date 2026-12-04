"""Behavioral regression tests for resolver-backed media validation."""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
import unittest
from unittest.mock import MagicMock

from kodi_test_runtime import CHANNELS, EXTENSIONS, RESPONSE, ROOT, URL, item, runtime, validation_module


class SourceValidationTests(unittest.TestCase):
    def test_extensionless_links_require_supported_api_filename(self):
        for channel in CHANNELS:
            validator = validation_module(channel)
            for filename, expected in [('movie.mkv', True), ('movie.MP4', True),
                    ('movie.mkv.exe', False), ('movie.txt', False), ('movie.html', False),
                    ('movie.mkv?x=1', False), ('movie.mkv ', False),
                    ('movie.mkv\x00', False), ('', False), (None, False), ([], False)]:
                with self.subTest(channel=channel, filename=filename):
                    details = validator.resolution_details({'link': URL, 'filename': filename})
                    self.assertIs(validator.is_supported_url(URL, EXTENSIONS, details), expected)

    def test_cdn_name_and_scraped_name_are_not_media_evidence(self):
        for channel in CHANNELS:
            validator = validation_module(channel)
            for url in ('https://cdn.debrid.it/error', 'https://other-cdn.example/download'):
                for details in (None, {}, {'filename': 'movie.mkv'},
                                {'url': url, 'filename': 'error.html'}):
                    with self.subTest(channel=channel, url=url, details=details):
                        self.assertFalse(validator.is_supported_url(url, EXTENSIONS, details))

    def test_metadata_is_bound_to_exact_url_and_not_mutated(self):
        for channel in CHANNELS:
            validator = validation_module(channel)
            details = validator.resolution_details(RESPONSE)
            before = dict(details)
            self.assertTrue(validator.is_supported_url(URL, EXTENSIONS, details))
            self.assertFalse(validator.is_supported_url(URL + '-different', EXTENSIONS, details))
            self.assertEqual(details, before)
            self.assertEqual(set(details), {'url', 'filename'})

    def test_api_failures_and_invalid_links_produce_no_metadata(self):
        for channel in CHANNELS:
            validator = validation_module(channel)
            for response in (None, '', [], {}, {'error': {'code': 'failure'}},
                             {'link': None}, {'link': ''}, {'link': 123}):
                with self.subTest(channel=channel, response=response):
                    self.assertEqual(validator.resolution_details(response), {})

    def test_metadata_fallback_requires_valid_http_url(self):
        rejected = [None, '', 'javascript:download', 'file:///download',
            'ftp://cdn.example/download', '//cdn.example/download',
            'https:///download', 'https://[invalid/download',
            'https://cdn.example:wrong/download', 'https://cdn.example:65536/download',
            'https://cdn.example:0/download', 'https://user:password@cdn.example/download',
            'https://cdn.example\n/download', ' https://cdn.example/download',
            'https://cdn.example/a b', 'https://cdn.example\x00/download',
            'https://cdn.example\\@other.example/download', 'https://cdn%2eexample/download']
        accepted = [URL, 'http://cdn.example/download', 'https://cdn.example:443/download',
                    'https://cdn.example/?id=opaque', 'https://cdn.example',
                    URL + '|User-Agent=Kodi Test', 'https://[2001:db8::1]/download']
        for channel in CHANNELS:
            validator = validation_module(channel)
            for url, expected in [(url, False) for url in rejected] + [(url, True) for url in accepted]:
                with self.subTest(channel=channel, url=url):
                    self.assertIs(validator.is_supported_url(url, EXTENSIONS,
                                  {'url': url, 'filename': 'movie.mkv'}), expected)

    def test_legacy_url_policy_is_preserved(self):
        urls = ['https://cdn.example/video.MKV', 'https://cdn.example/clip.mp4',
                'https://cdn.example/clip.avi', 'https://cdn.example/download',
                'https://cdn.example/document.txt', 'https://cdn.debrid.it/download',
                'https://example.plex.direct:32400/stream', 'https://torbox.example/token',
                'https://tb-cdn.example/token', 'plugin://plugin.video.composite_for_plex/play',
                'https://cdn.example/file?filename=legacy.mkv']
        for channel in CHANNELS:
            validator = validation_module(channel)
            for url in urls:
                expected = (any(extension in url.lower() for extension in EXTENSIONS)
                    or 'plex.direct:' in url or 'torbox' in url or 'tb-cdn' in url
                    or 'plugin://plugin.video.composite_for_plex' in url)
                with self.subTest(channel=channel, url=url):
                    self.assertEqual(validator.is_supported_url(url, EXTENSIONS), expected)

    def test_invalid_extension_lists_fail_closed_for_new_acceptance(self):
        for channel in CHANNELS:
            validator = validation_module(channel)
            for extensions in (None, [], ['', None, 0]):
                with self.subTest(channel=channel, extensions=extensions):
                    self.assertFalse(validator.is_supported_url(URL, extensions,
                                      {'url': URL, 'filename': 'movie.mkv'}))


class ResolutionIntegrationTests(unittest.TestCase):
    def test_magnet_metadata_comes_from_api_and_legacy_signature_still_works(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                self.assertEqual(rt.instance._resolve_playback_source(item()),
                                 (URL, {'url': URL, 'filename': RESPONSE['filename']}))
                self.assertTrue(rt.ad.resolve_magnet.call_args.kwargs['returnAll'])
                rt.ad.resolve_magnet.return_value = URL
                self.assertEqual(rt.instance.sourcesResolve(item()), URL)
                self.assertEqual(rt.instance.url, URL)
                self.assertNotIn('returnAll', rt.ad.resolve_magnet.call_args.kwargs)

    def test_hosters_and_cloud_keep_authoritative_filename(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                for source in (item(url='https://host.example/file'),
                               item(url='https://host.example/file', direct=True, provider='ad_cloud')):
                    url, details = rt.instance._resolve_playback_source(source)
                    self.assertEqual(url, URL)
                    self.assertEqual(details['filename'], RESPONSE['filename'])
                    call = rt.ad.unrestrict_link.call_args
                    self.assertTrue(call.kwargs.get('returnAll', False) or call.args[-1] is True)

    def test_failed_resolution_clears_old_metadata_and_ignores_scraper_hints(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                rt.ad.resolve_magnet.return_value = None
                details = {'url': URL, 'filename': 'stale.mkv'}
                self.assertIsNone(rt.instance.sourcesResolve(item(resolved_info=details,
                                  filename='scraped.mkv'), details))
                self.assertEqual(details, {})

    def test_other_debrid_providers_keep_string_contract_and_keywords(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                for provider, module_name, class_name in (
                    ('Real-Debrid', 'realdebrid', 'RealDebrid'),
                    ('Premiumize.me', 'premiumize', 'Premiumize'),
                    ('Offcloud', 'offcloud', 'Offcloud'), ('TorBox', 'torbox', 'TorBox')):
                    resolver = getattr(rt.modules['resources.lib.debrid.' + module_name], class_name).return_value
                    resolver.resolve_magnet.return_value = 'https://cdn.example/video.mkv'
                    url, details = rt.instance._resolve_playback_source(item(debrid=provider))
                    self.assertEqual(url, 'https://cdn.example/video.mkv')
                    self.assertEqual(details, {})
                    self.assertNotIn('returnAll', resolver.resolve_magnet.call_args.kwargs)
                    if provider in ('Real-Debrid', 'Premiumize.me'):
                        resolver.unrestrict_link.return_value = url
                        self.assertEqual(rt.instance.sourcesResolve(item(url='https://host.example/file',
                                         debrid=provider)), url)
                        resolver.unrestrict_link.assert_called_once_with('https://host.example/file')

    def test_other_cloud_resolvers_keep_original_call_signature(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                for provider in ('oc_cloud', 'pm_cloud', 'rd_cloud', 'tb_cloud'):
                    factory = MagicMock()
                    factory.return_value.resolve.return_value = 'https://cdn.example/video.mkv'
                    rt.instance.sourceDict = [(provider, factory)]
                    url, details = rt.instance._resolve_playback_source(item(
                        url='https://cloud.example/file', direct=True, provider=provider))
                    self.assertEqual(url, 'https://cdn.example/video.mkv')
                    self.assertEqual(details, {})
                    factory.return_value.resolve.assert_called_once_with('https://cloud.example/file')

    def test_manual_autoplay_and_next_episode_accept_verified_media(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                source = item()
                self.assertEqual(rt.instance.playItem('Fixture', [source], json.dumps([source]), {}), URL)
                self.assertEqual(rt.player.play_source.call_args.args[-2], URL)
                self.assertEqual(rt.instance.sourcesAutoPlay([source]), URL)
                rt.instance.preResolve([source], {'title': 'Fixture', 'season': 1, 'episode': 1})
                rt.control.playerWindow.setProperty.assert_any_call('umbrella.preResolved_nextUrl', URL)

    def test_all_playback_paths_reject_non_video_and_missing_filenames(self):
        for channel in CHANNELS:
            for filename in ('error.html', 'movie.mkv.exe', None):
                with self.subTest(channel=channel, filename=filename), runtime(channel) as rt:
                    rt.ad.resolve_magnet.return_value = {'link': 'https://cdn.debrid.it/error', 'filename': filename}
                    source = item()
                    self.assertIsNone(rt.instance.playItem('Fixture', [source], json.dumps([source]), {}))
                    rt.player.play_source.assert_not_called()
                    self.assertIsNone(rt.instance.sourcesAutoPlay([source]))
                    rt.instance.preResolve([source], {'season': 1, 'episode': 1})
                    calls = rt.control.playerWindow.setProperty.call_args_list
                    self.assertFalse(any(call.args[0] == 'umbrella.preResolved_nextUrl' for call in calls))

    def test_autoplay_advances_after_rejection_without_returning_rejected_url(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                rt.ad.resolve_magnet.side_effect = [
                    {'link': URL + '-bad', 'filename': 'error.html'}, dict(RESPONSE)]
                self.assertEqual(rt.instance.sourcesAutoPlay([item(hash='bad'), item(hash='good')]), URL)

    def test_resolution_metadata_is_isolated_between_overlapping_calls(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                barrier = Barrier(2)
                rt.instance.url = 'https://previous.example/selected.mkv'
                def resolve(magnet, info_hash, *args, **kwargs):
                    barrier.wait(timeout=2)
                    return {'link': URL + info_hash,
                            'filename': 'video.mkv' if info_hash == 'good' else 'error.html'}
                rt.ad.resolve_magnet.side_effect = resolve
                with ThreadPoolExecutor(max_workers=2) as executor:
                    good = executor.submit(rt.instance._resolve_playback_source, item(hash='good'))
                    bad = executor.submit(rt.instance._resolve_playback_source, item(hash='bad'))
                    good_url, good_details = good.result(timeout=3)
                    bad_url, bad_details = bad.result(timeout=3)
                self.assertEqual(good_details['url'], good_url)
                self.assertEqual(bad_details['url'], bad_url)
                self.assertIsNot(good_details, bad_details)
                self.assertTrue(rt.validator.is_supported_url(good_url, EXTENSIONS, good_details))
                self.assertFalse(rt.validator.is_supported_url(bad_url, EXTENSIONS, bad_details))
                self.assertEqual(rt.instance.url, 'https://previous.example/selected.mkv')

    def test_manual_worker_collects_its_own_result_even_if_shared_url_is_stale(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                rt.instance.url = URL + '-stale'
                rt.ad.resolve_magnet.return_value = None
                collected = []
                rt.instance._resolve_playback_source(item(), collected)
                self.assertEqual(collected, [(None, {})])

    def test_late_manual_worker_cannot_replace_the_selected_url(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                pending = []
                class DelayedFirstThread:
                    def __init__(self, target, args=()):
                        self.target, self.args = target, args
                        self.waiting = False

                    def start(self):
                        if not pending:
                            pending.append(self)
                            self.waiting = True
                        else:
                            self.target(*self.args)
                            pending[0].target(*pending[0].args)

                    def is_alive(self):
                        return self.waiting

                def resolve(magnet, info_hash, *args, **kwargs):
                    return {'link': URL + info_hash,
                            'filename': 'movie.mkv' if info_hash == 'good' else 'error.html'}
                rt.sources.Thread = DelayedFirstThread
                rt.ad.resolve_magnet.side_effect = resolve
                slow, good = item(hash='slow'), item(hash='good')
                self.assertEqual(rt.instance.playItem('Fixture', [slow, good], json.dumps([slow]), {}), URL + 'good')
                self.assertEqual(rt.player.play_source.call_args.args[-2], URL + 'good')
                self.assertEqual(rt.instance.url, URL + 'good')

    def test_autoplay_recovers_from_resolver_exception(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                rt.ad.resolve_magnet.side_effect = [RuntimeError('Fixture API failure'), dict(RESPONSE)]
                self.assertEqual(rt.instance.sourcesAutoPlay([item(hash='bad'), item(hash='good')]), URL)


class AllDebridContractTests(unittest.TestCase):
    def configured_resolver(self, rt, response):
        resolver = rt.ad_class()
        resolver._get = MagicMock(return_value=response)
        resolver.create_transfer = MagicMock(return_value='fixture-transfer')
        resolver.list_transfer = MagicMock(return_value={'statusCode': 4})
        resolver._get_magnet_files = MagicMock(return_value=[
            {'n': 'Fixture.Movie.mkv', 'l': 'https://host.example/fixture', 's': 1024}])
        resolver.delete_transfer = MagicMock()
        resolver.store_to_cloud = False
        return resolver

    def test_actual_magnet_resolver_preserves_default_and_optional_metadata(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                for return_all in (False, True):
                    resolver = self.configured_resolver(rt, dict(RESPONSE))
                    result = resolver.resolve_magnet('magnet:fixture', 'fixture', None, None,
                                                     'Fixture', returnAll=return_all)
                    self.assertEqual(result, RESPONSE if return_all else URL)
                    resolver.delete_transfer.assert_called_once_with('fixture-transfer')

    def test_api_failure_preserves_cleanup(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                for return_all in (False, True):
                    resolver = self.configured_resolver(rt, None)
                    self.assertIsNone(resolver.resolve_magnet('magnet:fixture', 'fixture', None, None,
                                      'Fixture', returnAll=return_all))
                    resolver.delete_transfer.assert_called_once_with('fixture-transfer')

    def test_store_to_cloud_is_preserved(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                resolver = self.configured_resolver(rt, dict(RESPONSE))
                resolver.store_to_cloud = True
                self.assertEqual(resolver.resolve_magnet('magnet:fixture', 'fixture', None, None,
                                 'Fixture', returnAll=True), RESPONSE)
                resolver.delete_transfer.assert_not_called()

    def test_cloud_cache_keys_and_default_return_type_are_preserved(self):
        for channel in CHANNELS:
            with self.subTest(channel=channel), runtime(channel) as rt:
                rt.ad.unrestrict_link.side_effect = lambda url, returnAll=False: dict(RESPONSE) if returnAll else URL
                cloud = rt.cloud.source()
                self.assertEqual(cloud.resolve('https://host.example/fixture'), URL)
                self.assertEqual(rt.cache.get.call_args.args[1:], (48, 'https://host.example/fixture'))
                self.assertEqual(cloud.resolve('https://host.example/fixture', returnAll=True), RESPONSE)
                self.assertEqual(rt.cache.get.call_args.args[1:], (48, 'https://host.example/fixture', True))

    def test_modified_modules_remain_python_38_syntax_compatible(self):
        for channel in CHANNELS:
            root = ROOT / channel / 'plugin.video.umbrella/resources/lib'
            for relative in ('modules/source_validation.py', 'modules/sources.py',
                             'debrid/alldebrid.py', 'cloud_scrapers/ad_cloud.py'):
                with self.subTest(channel=channel, file=relative):
                    source = (root / relative).read_text(encoding='utf-8')
                    ast.parse(source, feature_version=(3, 8))
                    compile(source, relative, 'exec')


if __name__ == '__main__':
    unittest.main()
