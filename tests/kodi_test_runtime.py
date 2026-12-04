"""Load actual resolver modules with Kodi and network boundaries replaced."""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ('matrix', 'nexus', 'omega', 'piers')
EXTENSIONS = ['.mkv', '.mp4', '.avi']
URL = 'https://cdn.example/opaque-download-token'
RESPONSE = {'link': URL, 'filename': 'Fixture.Movie.MKV', 'filesize': 1024}


def load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validation_module(channel):
    path = ROOT / channel / 'plugin.video.umbrella/resources/lib/modules/source_validation.py'
    return load_file('source_validation_' + channel, path)


class InlineThread:
    """Make dialog tests deterministic; overlapping resolutions have a separate test."""
    def __init__(self, target, args=()):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def is_alive(self):
        return False


@contextmanager
def runtime(channel):
    root = ROOT / channel / 'plugin.video.umbrella'
    modules = {}
    for package in ('resources', 'resources.lib', 'resources.lib.modules',
                    'resources.lib.database', 'resources.lib.debrid',
                    'resources.lib.cloud_scrapers', 'resources.lib.internal_scrapers',
                    'requests', 'urllib3', 'urllib3.util'):
        module = ModuleType(package)
        module.__path__ = []
        modules[package] = module
    control = MagicMock(name='Kodi control boundary')
    control.setting.side_effect = lambda key: '1' if key == 'progress.dialog' else 'false'
    meta = {'title': 'Fixture', 'year': 2020, 'imdb': 'tt0000000'}
    control.homeWindow.getProperty.side_effect = lambda key: json.dumps(meta) if key == 'fixture.meta' else ''
    control.monitor.abortRequested.return_value = False
    control.progressDialogBG.iscanceled.return_value = False
    control.condVisibility.side_effect = lambda key: key == 'Player.HasVideo'
    modules['resources.lib.modules.control'] = control
    for name in ('cleandate', 'debrid', 'log_utils', 'string_tools', 'source_preferences',
                 'scrape_utils', 'episode_mapping', 'player'):
        modules['resources.lib.modules.' + name] = MagicMock(name=name)
    modules['resources.lib.modules.source_preferences'].get.return_value = None
    modules['resources.lib.modules.episode_mapping'].source_coordinates.side_effect = (
        lambda item, metadata, season, episode: (season, episode))
    utils = MagicMock(name='Unchanged scraping utilities')
    utils.supported_video_extensions.return_value = list(EXTENSIONS)
    utils.extras_filter.return_value = []
    modules['resources.lib.modules.source_utils'] = utils
    for name in ('metacache', 'providerscache', 'cache'):
        modules['resources.lib.database.' + name] = MagicMock(name=name)
    cache = modules['resources.lib.database.cache']
    cache.get.side_effect = lambda function, expiry, *args: function(*args)
    modules['resources.lib.cloud_scrapers.cloud_utils'] = MagicMock()
    modules['resources.lib.cloud_scrapers.cloudSources'] = MagicMock()
    modules['resources.lib.internal_scrapers.internalSources'] = MagicMock()
    modules['requests'].Session = MagicMock()
    modules['requests.adapters'] = SimpleNamespace(HTTPAdapter=MagicMock())
    modules['urllib3.util.retry'] = SimpleNamespace(Retry=MagicMock())
    for provider, class_name in (('realdebrid', 'RealDebrid'), ('premiumize', 'Premiumize'),
                                 ('offcloud', 'Offcloud'), ('torbox', 'TorBox')):
        module = ModuleType('resources.lib.debrid.' + provider)
        setattr(module, class_name, MagicMock(name=class_name))
        modules[module.__name__] = module
    validator = validation_module(channel)
    modules['resources.lib.modules.source_validation'] = validator
    modules['resources.lib.modules.playback_metadata'] = load_file(
        'playback_metadata_' + channel, root / 'resources/lib/modules/playback_metadata.py')
    with patch.dict(sys.modules, modules), patch('socket.create_connection', side_effect=AssertionError('Network disabled in tests')):
        ad_module = load_file('resources.lib.debrid.alldebrid', root / 'resources/lib/debrid/alldebrid.py')
        with patch.dict(sys.modules, {'resources.lib.debrid.alldebrid': ad_module}):
            ad_class = ad_module.AllDebrid
            ad = MagicMock(name='AllDebrid API boundary')
            ad.resolve_magnet.return_value = dict(RESPONSE)
            ad.unrestrict_link.return_value = dict(RESPONSE)
            ad_module.AllDebrid = MagicMock(return_value=ad)
            cloud = load_file('resources.lib.cloud_scrapers.ad_cloud', root / 'resources/lib/cloud_scrapers/ad_cloud.py')
            sources = load_file('sources_' + channel, root / 'resources/lib/modules/sources.py')
            sources.Thread = InlineThread
            instance = object.__new__(sources.Sources)
            for name in ('meta', 'label', 'season', 'episode', 'title'):
                setattr(instance, name + 'Property', 'fixture.' + name)
            instance.title = 'Fixture'
            instance.meta = dict(meta)
            instance.highlight_color = 'FFFFFF'
            instance.debuglog = False
            instance.errorForSources = MagicMock()
            instance.sourceDict = [('ad_cloud', cloud.source)]
            yield SimpleNamespace(sources=sources, instance=instance, validator=validator,
                ad=ad, ad_class=ad_class, cloud=cloud, cache=cache, control=control,
                player=modules['resources.lib.modules.player'].Player.return_value,
                modules=modules)


def item(**changes):
    value = {'url': 'magnet:?xt=urn:btih:fixture', 'hash': 'fixture',
             'source': 'torrent', 'debrid': 'AllDebrid', 'direct': False,
             'provider': 'fixture', 'name': 'Scraped.name.is.not.evidence.mkv',
             'quality': '1080p', 'info': '', 'size': 1}
    value.update(changes)
    return value
