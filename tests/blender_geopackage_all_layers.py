import bpy, addon_utils, importlib, pathlib, sys
from unittest.mock import patch
from collections import Counter
from types import SimpleNamespace

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
module = importlib.import_module(root.name + '.operators.io_import_shp')
path = str(root / 'test-data' / 'Autobahn1_KBS9933.gpkg')

items = module.IMPORTGIS_OT_geopackage_layer.list_layers(SimpleNamespace(filepath=path), None)
assert items[0][0] == 'ALL', items
with patch.object(module, '_show_geopackage_import_options', return_value={'RUNNING_MODAL'}):
    result = bpy.ops.importgis.geopackage_layer('EXEC_DEFAULT', filepath=path, layer='ALL')
assert result == {'FINISHED'}, result
assert [module.split_layer(p)[1] for p in module._batch_files] == ['Autobahn1', 'Autobahn1_Linie', 'Autobahn1_Punkt']
class Settings(list):
    def add(self):
        item=SimpleNamespace()
        self.append(item)
        return item
dialog = SimpleNamespace(separateObjects=False, pointMarkers=False, layerSettings=Settings(),
    ifcClass='IfcBuildingElementProxy', ifcPredefinedType='', ifcUserDefinedType='', pointMarkerDiameter=1)
context = SimpleNamespace(scene=bpy.context.scene,
    window_manager=SimpleNamespace(invoke_props_dialog=lambda operator, width: {'RUNNING_MODAL'}))
with patch.object(module, '_init_crs_dialog'), patch.object(module, '_init_extrusion_choice'):
    result = module.IMPORTGIS_OT_shapefile_batch_props_dialog.invoke(dialog, context, None)
assert result == {'RUNNING_MODAL'} and dialog.separateObjects and dialog.pointMarkers
assert bpy.ops.bim.create_project() == {'FINISHED'}
result = bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, pointMarkers=True, useFieldName=True, fieldObjName='id')
assert result == {'FINISHED'}, result
model = tool.Ifc.get()
elements = model.by_type('IfcBuildingElementProxy')
assert len(elements) == 8, len(elements)
sets = Counter(tuple(sorted(get_psets(element))) for element in elements)
assert sets[('Allgemeine Informationen', 'Schutzgutbezogene Informationen')] == 3, sets
assert sets[('Allgemeine Infromationen', 'Schutzgutbezogene Informationen')] == 5, sets
assert all('Pset_GIS_Attributes' not in get_psets(element) for element in elements)
with patch.object(module, '_show_geopackage_import_options', return_value={'RUNNING_MODAL'}):
    result = bpy.ops.importgis.geopackage_layer('EXEC_DEFAULT', filepath=path, layer='LAYER:Autobahn1_Punkt')
assert result == {'FINISHED'}
assert module._batch_files == [path + '|layer=Autobahn1_Punkt']
print('GEOPACKAGE_ALL_LAYERS_OK')
