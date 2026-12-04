import importlib.util
from pathlib import Path
import tempfile
import unittest

path = Path(__file__).parents[1] / 'core' / 'shapefile_encoding.py'
spec = importlib.util.spec_from_file_location('shapefile_encoding', path)
encoding = importlib.util.module_from_spec(spec)
spec.loader.exec_module(encoding)


class ShapefileEncodingTests(unittest.TestCase):
	def setUp(self):
		self.temp = tempfile.TemporaryDirectory()
		self.addCleanup(self.temp.cleanup)
		self.shp = Path(self.temp.name) / 'layer.shp'
		header = bytearray(32)
		header[29] = 0x58
		self.shp.with_suffix('.dbf').write_bytes(header)

	def test_reads_dbf_western_european_language_driver(self):
		self.assertEqual(encoding.shapefile_encoding(self.shp), 'cp1252')

	def test_cpg_overrides_dbf_language_driver(self):
		self.shp.with_suffix('.CPG').write_text('65001', encoding='utf-8')
		self.assertEqual(encoding.shapefile_encoding(self.shp), 'utf-8')

	def test_unknown_explicit_cpg_is_reported(self):
		self.shp.with_suffix('.cpg').write_text('not-an-encoding', encoding='utf-8')
		with self.assertRaisesRegex(ValueError, 'Unknown text encoding'):
			encoding.shapefile_encoding(self.shp)

	def test_unspecified_defaults_to_utf8(self):
		self.shp.with_suffix('.dbf').unlink()
		self.assertEqual(encoding.shapefile_encoding(self.shp), 'utf-8')
