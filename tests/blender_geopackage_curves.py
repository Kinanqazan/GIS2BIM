"""Check extended WKB decoding preserves circular-arc control points."""
import addon_utils
import importlib
import pathlib
import math
import struct
import sys

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
gpkg = importlib.import_module(root.name + '.core.geopackage')
curves = importlib.import_module(root.name + '.core.curve_geometry')

def curve(kind, points):
    return b'\x01' + struct.pack('<II', kind, len(points)) + b''.join(
        struct.pack('<dd', *point) for point in points)

line = curve(2, [(0, 0), (1, 0)])
arc = curve(8, [(1, 0), (2, 1), (3, 0)])
compound = b'\x01' + struct.pack('<II', 9, 2) + line + arc
decoded, end = gpkg._wkb(compound, 0)
assert end == len(compound)
assert decoded['type'] == 'CompoundCurve'
assert decoded['geometries'][1] == {
    'type': 'CircularString', 'coordinates': [[1, 0], [2, 1], [3, 0]]}
collection = b'\x01' + struct.pack('<II', 7, 1) + compound
decoded, end = gpkg._wkb(collection, 0)
assert end == len(collection) and decoded['geometries'][0]['type'] == 'CompoundCurve'
arc = curves.curve_points({'type': 'CircularString', 'coordinates':
    [[3500000, 5400000], [3500001, 5400001], [3500002, 5400000]]})
assert [3500001, 5400001] in arc
assert max(abs(math.hypot(x-3500001, y-5400000)-1) for x, y in arc) < 1e-8
circle = curves.curve_points({'type': 'CircularString', 'coordinates': [[1, 0], [-1, 0], [1, 0]]})
assert circle[0] == circle[-1] == [1, 0] and [-1, 0] in circle
try:
    gpkg._wkb(b'\x01' + struct.pack('<I', 2001), 0)
except ValueError as exc:
    assert 'Measured (M) coordinates' in str(exc)
else:
    raise AssertionError('Measured coordinates must not be silently discarded')
print('GEOPACKAGE_CURVE_DECODE_OK')
