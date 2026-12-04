import importlib.util
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch


path = Path(__file__).parents[1] / 'core' / 'proj' / 'shapefile_crs.py'
spec = importlib.util.spec_from_file_location('shapefile_crs', path)
crs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crs)


class InspectCRSTests(unittest.TestCase):
	@unittest.skipUnless(importlib.util.find_spec('pyproj'), 'pyproj is unavailable')
	def test_utm_suggestion_requires_a_single_valid_zone(self):
		self.assertEqual(crs.suggest_wgs84_utm((-7.61, 39.23, -7.21, 39.50)), 'EPSG:32629')
		self.assertIsNone(crs.suggest_wgs84_utm((-7, 39, 2, 40)))
		self.assertIsNone(crs.suggest_wgs84_utm((-1, -1, 1, 1)))
		self.assertIsNone(crs.suggest_wgs84_utm((0, 85, 1, 86)))
		self.assertIsNone(crs.suggest_wgs84_utm(None))
	@unittest.skipUnless(importlib.util.find_spec('pyproj'), 'pyproj is unavailable')
	def test_reads_shapefile_crs_without_external_projinfo(self):
		from pyproj import CRS
		with tempfile.TemporaryDirectory() as folder:
			shp = Path(folder) / 'layer.shp'
			shp.with_suffix('.prj').write_text(CRS.from_epsg(25832).to_wkt('WKT1_ESRI'), encoding='utf-8')
			with patch.object(crs, '_projinfo_path', side_effect=AssertionError('external tool used')):
				inspection = crs.inspect_shapefile_crs(shp)
			self.assertEqual(inspection['crs']['type'], 'ProjectedCRS')
			self.assertEqual(inspection['candidates'][0], ('EPSG:25832', 100))

	@unittest.skipUnless(importlib.util.find_spec('pyproj'), 'pyproj is unavailable')
	def test_invalid_prj_reports_crs_error(self):
		with tempfile.TemporaryDirectory() as folder:
			shp = Path(folder) / 'layer.shp'
			shp.with_suffix('.prj').write_text('not a CRS', encoding='utf-8')
			with self.assertRaisesRegex(crs.CRSInspectionError, 'Could not parse'):
				crs.inspect_shapefile_crs(shp)

	def test_missing_prj_is_not_guessed(self):
		with patch.object(Path, 'is_file', return_value=False), patch.object(Path, 'glob', return_value=[]):
			with self.assertRaisesRegex(crs.CRSInspectionError, 'Missing .prj'):
				crs.inspect_shapefile_crs(Path('layer.shp'))

	def test_compound_crs_and_uncertain_candidates_are_preserved(self):
		definition = {'type': 'CompoundCRS', 'name': 'Example', 'components': [
			{'type': 'ProjectedCRS', 'name': 'Horizontal'},
			{'type': 'VerticalCRS', 'name': 'Vertical'},
		]}
		output = 'PROJJSON:\n' + json.dumps(definition) + '\nIdentification match count: 2\nEPSG:9933: 70 %\nEPSG:9929: 70 %\n'
		result = type('Result', (), {'returncode': 0, 'stdout': output, 'stderr': ''})()
		stat = type('Stat', (), {'st_size': 100})()
		with patch.object(Path, 'is_file', return_value=True), patch.object(Path, 'stat', return_value=stat), \
			patch.object(crs, '_load_pyproj', return_value=None), \
			patch.object(crs, '_projinfo_path', return_value=Path('/mock/projinfo')), \
			patch.object(crs.subprocess, 'run', return_value=result):
			inspection = crs.inspect_shapefile_crs(Path('layer.shp'))
		self.assertEqual(inspection['crs'], definition)
		self.assertEqual(inspection['candidates'], [('EPSG:9933', 70), ('EPSG:9929', 70)])

	def test_unavailable_proj_reports_error(self):
		stat = type('Stat', (), {'st_size': 100})()
		with patch.object(Path, 'is_file', return_value=True), patch.object(Path, 'stat', return_value=stat), \
			patch.object(crs, '_load_pyproj', return_value=None), \
			patch.object(crs, '_projinfo_path', return_value=None):
			with self.assertRaisesRegex(crs.CRSInspectionError, 'unavailable'):
				crs.inspect_shapefile_crs(Path('layer.shp'))


if __name__ == '__main__':
	unittest.main()
