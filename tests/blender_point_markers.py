"""Exercise point marker imports in Blender background mode."""
import importlib
import sys
import uuid
from pathlib import Path
import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
addon = addon_utils.enable(root.name, default_set=True)
assert addon is not None
mod = importlib.import_module(root.name + '.operators.io_import_shp')
shp = importlib.import_module(root.name + '.core.lib.shapefile')
scene = addon.geoscene.GeoScene()
scene.crs = 'EPSG:3857'
scene.setOriginPrj(0, 0, synch=False)
tmp = root / "tests"
fixture_id = uuid.uuid4().hex
paths = []
for i in range(2):
    path = str(Path(tmp) / ('_points_%s_%d.shp' % (fixture_id, i)))
    with shp.Writer(path, shapeType=shp.POINTZ) as writer:
        writer.field('NAME', 'C')
        writer.pointz(10 + i * 10, 5, 3)
        writer.record('Marker%d' % i)
    paths.append(path)
mod._batch_files = paths
result = bpy.ops.importgis.shapefile_batch_props_dialog(
    'EXEC_DEFAULT', assignIFC=False, separateObjects=True, vertsElevSource='GEOM',
    pointMarkers=True, pointMarkerDiameter=2, useFieldName=True, fieldObjName='NAME')
assert 'FINISHED' in result, result
for i in range(2):
    obj = bpy.data.objects['Marker%d' % i]
    assert len(obj.data.polygons) > 0
    coords = [obj.matrix_world @ v.co for v in obj.data.vertices]
    for axis, center in enumerate((10 + i * 10, 5, 3)):
        lo = min(v[axis] for v in coords)
        hi = max(v[axis] for v in coords)
        assert abs(lo - (center - 1)) < 1e-4 and abs(hi - (center + 1)) < 1e-4, (axis, lo, hi)
result = bpy.ops.importgis.shapefile(filepath=paths[0], shpCRS='EPSG:3857',
    elevSource='GEOM', pointMarkers=True, pointMarkerDiameter=2, separateObjects=False)
assert 'FINISHED' in result, result
assert len(bpy.context.active_object.data.polygons) > 0
result = bpy.ops.importgis.shapefile(filepath=paths[0], shpCRS='EPSG:3857',
    elevSource='GEOM', pointMarkers=False, separateObjects=False)
assert 'FINISHED' in result, result
assert len(bpy.context.active_object.data.vertices) == 1
assert len(bpy.context.active_object.data.polygons) == 0
for path in paths:
    for ext in ('.shp', '.shx', '.dbf'):
        Path(path).with_suffix(ext).unlink(missing_ok=True)
print('POINT_MARKERS_OK')

