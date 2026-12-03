"""Run in background Blender with Bonsai and QGIS installed."""
import importlib
import json
from pathlib import Path
import sys
import tempfile

import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
from ifcopenshell.util.unit import calculate_unit_scale
from ifcopenshell.util.geolocation import auto_xyz2enh
from ifcopenshell.util.placement import get_local_placement

mod = importlib.import_module(root.name + '.operators.io_import_shp')
assert bpy.ops.bim.create_project() == {'FINISHED'}
with tempfile.NamedTemporaryFile(dir=root / 'tests', suffix='.geojson', mode='w', delete=False) as fixture:
    json.dump(dict(type='Feature', geometry=dict(type='Point', coordinates=[9, 0]),
                   properties=dict(label='Survey', height=4)), fixture)
try:
    mod._batch_files = [fixture.name]
    result = bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
        targetCRS='EPSG:32632', confirmCRS=True, useFieldName=True, fieldObjName='label',
        pointMarkers=True, separateObjects=True, psetName='SurveyProperties')
    assert result == {'FINISHED'}
    model = tool.Ifc.get()
    entity = next(e for e in model.by_type('IfcElement') if e.Name == 'Survey')
    assert get_psets(entity)['SurveyProperties']['height'] == 4
    local = get_local_placement(entity.ObjectPlacement)[:3, 3]
    scale = calculate_unit_scale(model)
    xyz = auto_xyz2enh(model, *local)
    assert abs(xyz[0] * scale - 500000) < .01 and abs(xyz[1] * scale) < .01, (xyz, scale)
finally:
    Path(fixture.name).unlink(missing_ok=True)
print('GEOJSON_IFC_OK')
