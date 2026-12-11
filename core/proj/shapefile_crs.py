"""Inspect shapefile CRS metadata without guessing an authority code.

An ESRI .prj can omit EPSG identifiers, contain a compound horizontal/vertical
CRS, or match several database entries.  Candidate matches are evidence for a
user to review, not permission to change a model's georeferencing.
"""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess


class CRSInspectionError(ValueError):
	pass


def _load_pyproj():
	try:
		import pyproj
		from pyproj import CRS, network
		from pyproj.transformer import TransformerGroup
		if not callable(CRS.from_user_input) or not callable(network.is_network_enabled) or not callable(TransformerGroup):
			return None
		return pyproj
	except (ImportError, AttributeError, OSError):
		return None


def suggest_wgs84_utm(bounds):
	"""Suggest a UTM CRS only when one WGS84 UTM zone covers the whole extent."""
	if not bounds or len(bounds) != 4:
		return None
	try:
		west, south, east, north = (float(value) for value in bounds)
		if (not all(math.isfinite(value) for value in (west, south, east, north))
				or not (-180 <= west <= east <= 180 and -80 <= south <= north <= 84)
				or east - west > 6):
			return None
		from pyproj.aoi import AreaOfInterest
		from pyproj.database import query_utm_crs_info
		matches = query_utm_crs_info(datum_name='WGS 84',
			area_of_interest=AreaOfInterest(west, south, east, north), contains=True)
		return 'EPSG:' + matches[0].code if len(matches) == 1 else None
	except (ImportError, ValueError, TypeError, RuntimeError):
		return None


def _qgis_roots():
	"""Find QGIS installations independently of a standalone PROJ on PATH."""
	path = shutil.which('projinfo')
	if path:
		yield Path(path).parent.parent
	for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramW6432')):
		if root:
			yield from sorted(Path(root).glob('QGIS*'), reverse=True)


def _projinfo_path():
	path = shutil.which('projinfo')
	if path:
		return Path(path)
	if os.name == 'nt':
		for qgis in _qgis_roots():
			candidate = qgis / 'bin' / 'projinfo.exe'
			if candidate.is_file():
				return candidate
	return None


def inspect_shapefile_crs(filepath):
	"""Return the parsed CRS and identification candidates from a .prj file.

	Uses pyproj when available, otherwise PROJ's ``projinfo``. No network
	lookup is performed. Missing or unparseable metadata is never guessed.
	"""
	shp = Path(filepath)
	prj = shp.with_suffix('.prj')
	if not prj.is_file():
		alternatives = list(shp.parent.glob(shp.stem + '.*'))
		prj = next((p for p in alternatives if p.suffix.lower() == '.prj'), prj)
	if not prj.is_file():
		raise CRSInspectionError('Missing .prj file for ' + shp.name)
	if prj.stat().st_size > 1048576:
		raise CRSInspectionError('CRS definition is unexpectedly large: ' + prj.name)
	pyproj = _load_pyproj()
	if pyproj is not None:
		try:
			crs = pyproj.CRS.from_wkt(prj.read_text(encoding='utf-8-sig'))
			matches = [('EPSG:' + match.code, match.confidence)
				for match in crs.list_authority(auth_name='EPSG')]
			return {'path': str(prj), 'crs': crs.to_json_dict(), 'candidates': matches}
		except (ValueError, RuntimeError, OSError, UnicodeError) as exc:
			raise CRSInspectionError('Could not parse ' + prj.name + ': ' + str(exc)) from exc
	projinfo = _projinfo_path()
	if projinfo is None:
		raise CRSInspectionError('PROJ projinfo is unavailable; install QGIS or PROJ to inspect .prj files')
	env = os.environ.copy()
	env['PROJ_NETWORK'] = 'OFF'
	data = projinfo.parent.parent / 'share' / 'proj'
	if (data / 'proj.db').is_file():
		env['PROJ_DATA'] = str(data)
		env.pop('PROJ_LIB', None)
	try:
		result = subprocess.run([str(projinfo), '--identify', '-o', 'PROJJSON', '@' + str(prj)],
			capture_output=True, text=True, encoding='utf-8', errors='replace',
			timeout=20, env=env, check=False,
			creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
	except (OSError, subprocess.TimeoutExpired) as exc:
		raise CRSInspectionError('Could not run projinfo: ' + str(exc)) from exc
	if result.returncode:
		raise CRSInspectionError('Could not parse ' + prj.name + ': ' + result.stderr.strip())
	try:
		start = result.stdout.index('{')
		crs, end = json.JSONDecoder().raw_decode(result.stdout[start:])
		match_text = result.stdout[start + end:]
		matches = [(m.group(1).upper(), int(m.group(2))) for m in
			re.finditer(r'(?m)^\s*(EPSG:\d+)\s*:\s*(\d+)\s*%\s*$', match_text, re.IGNORECASE)]
	except (ValueError, json.JSONDecodeError) as exc:
		raise CRSInspectionError('Unexpected projinfo output for ' + prj.name) from exc
	return {'path': str(prj), 'crs': crs, 'candidates': matches}


def inspect_shapefile_set(filepaths, inspect_file=inspect_shapefile_crs):
	"""Group selected files by exact .prj content, preserving per-file errors."""
	groups = {}
	errors = []
	for filepath in filepaths:
		try:
			inspection = inspect_file(filepath)
			key = json.dumps(inspection['crs'], sort_keys=True)
			if key not in groups:
				groups[key] = {'crs': inspection['crs'], 'candidates': inspection['candidates'], 'files': []}
			groups[key]['files'].append(str(filepath))
		except (ValueError, OSError) as exc:
			errors.append((str(filepath), str(exc)))
	return list(groups.values()), errors


def transform_coordinates(source, target, points=None):
	"""Choose the best offline, non-ballpark PROJ operation and transform XY.

	A caller must present the operation accuracy to
	the user and must not silently substitute the returned target for a CRS they
	have not selected.
	"""
	if _load_pyproj() is not None:
		from .coordinate_worker import main
		request = {'source': source, 'target': target}
		if points is not None:
			request['points'] = points
		try:
			return main(request)
		except (ValueError, RuntimeError, ImportError, AttributeError, OSError) as exc:
			raise CRSInspectionError(str(exc)) from exc
	if os.name != 'nt':
		raise CRSInspectionError('Coordinate transformation requires a QGIS installation')
	for root in _qgis_roots():
		python = root / 'bin' / 'python.exe'
		homes = sorted((root / 'apps').glob('Python3*'), reverse=True)
		if (root / 'bin' / 'projinfo.exe').is_file() and python.is_file() and homes and (root / 'share' / 'proj' / 'proj.db').is_file():
			break
	else:
		raise CRSInspectionError('QGIS Python with pyproj is unavailable')
	env = os.environ.copy()
	env['PYTHONHOME'] = str(homes[0])
	env['PROJ_DATA'] = str(root / 'share' / 'proj')
	env['PROJ_NETWORK'] = 'OFF'
	env.pop('PYTHONPATH', None)
	env.pop('PROJ_LIB', None)
	request = {'source': source, 'target': target}
	if points is not None:
		request['points'] = points
	try:
		result = subprocess.run([str(python), str(Path(__file__).with_name('coordinate_worker.py'))],
			input=json.dumps(request), capture_output=True, text=True, encoding='utf-8',
			errors='replace', env=env, timeout=60,
			creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
		response = json.loads(result.stdout)
	except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
		raise CRSInspectionError('Could not run QGIS coordinate transformation: ' + str(exc)) from exc
	if result.returncode or not response.get('ok'):
		raise CRSInspectionError(response.get('error') or result.stderr or 'Coordinate transformation failed')
	return response['result']
