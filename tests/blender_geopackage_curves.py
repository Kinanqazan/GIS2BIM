"""Check extended WKB decoding preserves circular-arc control points."""
import addon_utils
import importlib
import pathlib
import struct
import sys

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
gpkg = importlib.import_module(root.name + '.core.geopackage')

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
print('GEOPACKAGE_CURVE_DECODE_OK')
