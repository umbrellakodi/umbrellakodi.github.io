"""Validate playback candidates without depending on Kodi or making requests."""
from urllib.parse import urlsplit


_LEGACY_URL_MARKERS = ('plex.direct:', 'torbox', 'tb-cdn', 'plugin://plugin.video.composite_for_plex')


def resolution_details(response):
	"""Keep the URL and filename from one successful resolver API response."""
	if not isinstance(response, dict): return {}
	url = response.get('link')
	if not isinstance(url, str) or not url: return {}
	return {'url': url, 'filename': response.get('filename')}


def _is_http_url(url):
	"""Check HTTP URL syntax for the additional metadata-based acceptance path."""
	if any(ord(character) < 32 or ord(character) == 127 for character in url): return False
	base_url = url.partition('|')[0]  # Kodi appends request options after this separator.
	if any(character.isspace() for character in base_url): return False
	try:
		parsed = urlsplit(base_url)
		if parsed.scheme not in ('http', 'https') or not parsed.hostname: return False
		if parsed.username is not None or parsed.password is not None: return False
		if '\\' in parsed.netloc or '%' in parsed.hostname: return False
		port = parsed.port  # Accessing this property also validates the port's range.
		return port is None or port > 0
	except ValueError:
		return False


def is_supported_url(url, video_extensions, details=None):
	"""Preserve legacy checks; also accept a matching API-reported video filename.

	Only resolver API responses may supply details, never scraped source names.
	Details belong to one resolution attempt and must match its exact URL. This
	keeps stale metadata, failed resolutions and CDN hostnames from bypassing
	the supported-media check. The original URL is passed to Kodi unchanged.
	"""
	if not isinstance(url, str) or not url: return False
	extensions = tuple(extension for extension in (video_extensions or ())
		if isinstance(extension, str) and extension)
	if any(extension in url.lower() for extension in extensions): return True
	if any(marker in url for marker in _LEGACY_URL_MARKERS): return True
	if not isinstance(details, dict) or details.get('url') != url: return False
	filename = details.get('filename')
	if not isinstance(filename, str) or not filename: return False
	if any(ord(character) < 32 or ord(character) == 127 for character in filename): return False
	if not extensions or not filename.lower().endswith(extensions): return False
	return _is_http_url(url)
