# -*- coding: utf-8 -*-
"""
	Umbrella Add-on
	Shared storage for the 'watched' cache table of the sync databases
	(traktsync, simklsync, mdbsync, customtraktsync, floppysync, scrobsync, punchplaysync).

	Values used to be stored as repr() text and read back with ast.literal_eval, which
	compiles the text as Python source and is slow on large progress blobs. Values that
	survive JSON unchanged are now stored as JSON (decoded in C). They live under a
	separate key prefix so an older Umbrella never meets a format it cannot read; an old
	row is converted the first time it is read, keeping its date, and the old row is
	removed.

	Values holding tuples, sets or non-string dict keys (syncTVShows, syncSeasons) are
	stored as JSON too, with those parts tagged so they come back as exactly the same
	types. Releases that only know plain JSON cannot read tags, so tagged values have a
	key prefix of their own. Anything else keeps repr().
"""

from ast import literal_eval
import json
from sqlite3 import OperationalError
from time import time

JSON_PREFIX = 'json:'
KEY_PREFIX = 'j:'
TAGGED_PREFIX = 'json2:'
TAGGED_KEY_PREFIX = 'j2:'
_TAGS = ('__t__', '__s__', '__d__') # tuple, set, dict stored as [key, value] pairs


def is_json_safe(obj):
	"""True if obj comes back from JSON with exactly the same types and values."""
	t = type(obj)
	if t is str or t is bool or t is int or obj is None: return True
	if t is float: return obj == obj and obj not in (float('inf'), float('-inf'))
	if t is list: return all(is_json_safe(x) for x in obj)
	if t is dict: return all(type(k) is str and is_json_safe(v) for k, v in obj.items())
	return False


def _tag(obj):
	"""obj with everything JSON would change wrapped in a tag. TypeError if it cannot be."""
	t = type(obj)
	if t is str or t is bool or t is int or obj is None: return obj
	if t is float:
		if obj != obj or obj in (float('inf'), float('-inf')): raise TypeError('not finite')
		return obj
	if t is list: return [_tag(x) for x in obj]
	if t is tuple: return {'__t__': [_tag(x) for x in obj]}
	if t is set: return {'__s__': [_tag(x) for x in obj]}
	if t is dict:
		# Real data that looks like a tag is stored as pairs, so it cannot be mistaken for one.
		if all(type(k) is str for k in obj) and not (len(obj) == 1 and next(iter(obj)) in _TAGS):
			return {k: _tag(v) for k, v in obj.items()}
		return {'__d__': [[_tag(k), _tag(v)] for k, v in obj.items()]}
	raise TypeError('cannot tag %s' % t)


def _untag(obj):
	if len(obj) == 1:
		if '__t__' in obj: return tuple(obj['__t__'])
		if '__d__' in obj: return {k: v for k, v in obj['__d__']}
		if '__s__' in obj: return set(obj['__s__'])
	return obj


def encode_value(obj):
	if obj is None: return None # stored as NULL, as before (404 rows)
	if is_json_safe(obj): return JSON_PREFIX + json.dumps(obj, separators=(',', ':'))
	try: return TAGGED_PREFIX + json.dumps(_tag(obj), separators=(',', ':'))
	except TypeError: return repr(obj)


def decode_value(raw):
	if raw is None: return None
	if raw.startswith(JSON_PREFIX): return json.loads(raw[len(JSON_PREFIX):])
	if raw.startswith(TAGGED_PREFIX): return json.loads(raw[len(TAGGED_PREFIX):], object_hook=_untag)
	return literal_eval(raw)


def _keys(key):
	"""Every key a value may be stored under, oldest format first."""
	return key, KEY_PREFIX + key, TAGGED_KEY_PREFIX + key


def _key_for(key, encoded):
	tagged = encoded is not None and encoded.startswith(TAGGED_PREFIX)
	return (TAGGED_KEY_PREFIX if tagged else KEY_PREFIX) + key


def _no_table(exc):
	return 'no such table' in str(exc).lower()


def _open(connect):
	dbcon = connect()
	return dbcon, dbcon.cursor()


def _close(dbcur, dbcon):
	try: dbcur.close()
	except: pass
	try: dbcon.close()
	except: pass


def _rows(dbcur, key):
	"""[(stored_key, value, date)] for key, best first.

	More than one exists only if an older Umbrella ran after this one (it never sees the
	newer keys). The newest row wins; on equal dates the older format does, being the later write."""
	keys = _keys(key)
	found = []
	for row in dbcur.execute('''SELECT key, value, date FROM watched WHERE key IN (?, ?, ?)''', keys).fetchall():
		if isinstance(row, dict): found.append((row['key'], row['value'], row['date']))
		else: found.append(tuple(row))
	found.sort(key=lambda row: (-(row[2] or 0), keys.index(row[0])))
	return found


def _store(dbcur, key, encoded, date):
	target = _key_for(key, encoded)
	dbcur.execute('''INSERT OR REPLACE INTO watched Values (?, ?, ?)''', (target, encoded, date))
	dbcur.execute('''DELETE FROM watched WHERE key IN (?, ?)''', [k for k in _keys(key) if k != target])


def _best(found):
	"""(stored_key, encoded, date) of the first readable row, or None."""
	for stored_key, value, date in found:
		if value is not None and not value.startswith((JSON_PREFIX, TAGGED_PREFIX)):
			try: value = encode_value(literal_eval(value))
			except Exception: continue # unreadable: fall back to the next row, else a miss
		return stored_key, value, date
	return None


def read_raw(connect, key):
	"""(stored_text, date) for key, or None. A row from an older version is converted first."""
	dbcon, dbcur = _open(connect)
	try:
		try: found = _rows(dbcur, key)
		except OperationalError as exc:
			if _no_table(exc): return None
			raise
		best = _best(found)
		if best is None: return None
		stored_key, value, date = best
		if len(found) > 1 or stored_key != _key_for(key, value) or value != found[0][1]:
			# Only ever replace the rows that were read: another thread may have stored a
			# fresh result meanwhile. If the database is busy, convert on a later read.
			try:
				dbcur.execute('BEGIN IMMEDIATE')
				if _rows(dbcur, key) == found: _store(dbcur, key, value, date)
				dbcon.commit()
			except OperationalError: pass
		return value, date
	finally: _close(dbcur, dbcon)


def read(connect, key):
	"""(value, date) for key, or None."""
	row = read_raw(connect, key)
	if row is None: return None
	return decode_value(row[0]), row[1]


def read_many(connect, keys):
	"""{key: (stored_text, date)} for the keys that exist, over one connection. Nothing is converted."""
	result = {}
	dbcon, dbcur = _open(connect)
	try:
		for key in keys:
			best = _best(_rows(dbcur, key))
			if best is not None: result[key] = best[1:]
	except OperationalError as exc:
		if not _no_table(exc): raise
	finally: _close(dbcur, dbcon)
	return result


def write_many(connect, values):
	"""Store {key: value} over one connection."""
	dbcon, dbcur = _open(connect)
	try:
		dbcur.execute('''CREATE TABLE IF NOT EXISTS watched (key TEXT, value TEXT, date INTEGER, UNIQUE(key));''')
		for key, value in values.items(): _store(dbcur, key, encode_value(value), int(time()))
		dbcon.commit()
	finally: _close(dbcur, dbcon)


def write_encoded(connect, key, encoded):
	dbcon, dbcur = _open(connect)
	try:
		dbcur.execute('''CREATE TABLE IF NOT EXISTS watched (key TEXT, value TEXT, date INTEGER, UNIQUE(key));''')
		_store(dbcur, key, encoded, int(time()))
		dbcon.commit()
	finally: _close(dbcur, dbcon)


def write(connect, key, obj):
	write_encoded(connect, key, encode_value(obj))


def write_text(connect, key, text):
	"""Store a value given as repr() text (or None), as older callers pass it."""
	write(connect, key, None if text is None else literal_eval(text))


def delete(connect, key):
	dbcon, dbcur = _open(connect)
	try:
		try: dbcur.execute('''DELETE FROM watched WHERE key IN (?, ?, ?)''', _keys(key))
		except OperationalError as exc:
			if _no_table(exc): return
			raise
		dbcon.commit()
	finally: _close(dbcur, dbcon)


def date(connect, key):
	"""The newest stored date for key, or None. Does not convert or decode the value."""
	dbcon, dbcur = _open(connect)
	try:
		try: found = _rows(dbcur, key)
		except OperationalError as exc:
			if _no_table(exc): return None
			raise
		return found[0][2] if found else None
	finally: _close(dbcur, dbcon)


def legacy_row(connect, key):
	"""The row for key as older code expects it: value as repr() text (or None)."""
	row = read_raw(connect, key)
	if row is None: return None
	value, stamp = row
	if value is not None and value.startswith((JSON_PREFIX, TAGGED_PREFIX)): value = repr(decode_value(value))
	return {'key': key, 'value': value, 'date': stamp}
