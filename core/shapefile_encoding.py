"""Read Shapefile text encoding from its .cpg or DBF language driver."""
import codecs
from pathlib import Path


# Common DBF language-driver IDs, including ESRI's Latin-1 convention for 0x57.
_LANGUAGE_DRIVERS = {
	0x01: 'cp437', 0x02: 'cp850', 0x03: 'cp1252', 0x13: 'cp932',
	0x1f: 'cp852', 0x26: 'cp866', 0x4d: 'cp936', 0x4e: 'cp949',
	0x4f: 'cp950', 0x50: 'cp874', 0x57: 'iso8859-1', 0x58: 'cp1252',
	0x59: 'cp1252', 0xc8: 'cp1250', 0xc9: 'cp1251', 0xca: 'cp1254',
	0xcb: 'cp1253', 0xcc: 'cp1257',
}


def _sidecar(path, extension):
	path = Path(path)
	for candidate in (path.with_suffix(extension), path.with_suffix(extension.upper())):
		if candidate.is_file():
			return candidate
	return None


def shapefile_encoding(filepath):
	"""Prefer an explicit .cpg, then DBF language driver, then UTF-8."""
	cpg = _sidecar(filepath, '.cpg')
	if cpg:
		try:
			label = cpg.read_text(encoding='utf-8-sig').strip().strip('"\'')
		except (OSError, UnicodeError) as exc:
			raise ValueError('Cannot read text encoding from ' + cpg.name) from exc
		if label.isdigit():
			label = 'cp' + label
		elif label.upper().startswith('ANSI '):
			label = 'cp' + label[5:].strip()
		try:
			return codecs.lookup(label).name
		except LookupError as exc:
			raise ValueError('Unknown text encoding in ' + cpg.name + ': ' + label) from exc
	dbf = _sidecar(filepath, '.dbf')
	if dbf:
		with dbf.open('rb') as stream:
			stream.seek(29)
			driver = stream.read(1)
		if driver and driver[0] in _LANGUAGE_DRIVERS:
			return _LANGUAGE_DRIVERS[driver[0]]
	return 'utf-8'
