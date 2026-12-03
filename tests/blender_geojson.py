"""Run with Blender in background to verify GeoJSON through the batch dialog."""
import importlib
import json
import sys
import tempfile
from pathlib import Path

import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
addon = addon_utils.enable(root.name, default_set=True)
assert addon
mod = importlib.import_module(root.name + '.operators.io_import_shp')

def feature(name, kind, coords):
    return dict(type='Feature', geometry=dict(type=kind, coordinates=coords),
                properties=dict(name=name, height=2, DeletionFlag='retained'))

with tempfile.NamedTemporaryFile(dir=root / 'tests', suffix='.geojson', delete=False) as fixture:
    path = Path(fixture.name)
try:
    data = dict(type='FeatureCollection', features=[
        feature('Parcel', 'Polygon', [[[0,0],[4,0],[4,2],[0,2],[0,0]]]),
        feature('Track', 'MultiLineString', [[[0,0],[1,1]], [[2,2],[3,3]]]),
        feature('Markers', 'MultiPoint', [[1,1,6],[3,4,8]])])
    path.write_text(json.dumps(data))
    assert mod._inspect_vector_crs(path)['candidates'] == [('EPSG:4326', 100)]
    data['crs'] = dict(type='name', properties=dict(name='urn:ogc:def:crs:EPSG::3857'))
    path.write_text(json.dumps(data))
    assert mod._inspect_vector_crs(path)['candidates'] == [('EPSG:3857', 100)]
    mod._batch_files = [str(path)]
    assert mod._batch_common_fields(mod._batch_files, numeric=True) == ['height']
    scene = addon.geoscene.GeoScene()
    scene.crs = 'EPSG:3857'
    scene.setOriginPrj(0, 0, synch=False)
    result = bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=False,
        separateObjects=True, pointMarkers=False, vertsElevSource='GEOM', useFieldName=True, fieldObjName='name',
        useFieldExtrude=True, fieldExtrudeName='height', useRandomColor=True, fieldColorName='name')
    assert result == {'FINISHED'}
    for name in ('Parcel', 'Track', 'Markers'):
        obj = bpy.data.objects[name]
        assert obj['DeletionFlag'] == 'retained' and obj.data.materials
        z = [v.co.z + obj.location.z for v in obj.data.vertices]
        assert (min(z), max(z)) == ((6, 10) if name == 'Markers' else (0, 2)), (name, z)
finally:
    path.unlink(missing_ok=True)
print('GEOJSON_IMPORT_OK')
