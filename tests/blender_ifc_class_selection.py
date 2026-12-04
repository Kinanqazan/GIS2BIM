import addon_utils
import bpy
import importlib
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
module = importlib.import_module(root.name + '.operators.io_import_shp')

for rna in (bpy.ops.importgis.shapefile_props_dialog.get_rna_type(),
            bpy.ops.importgis.shapefile_batch_props_dialog.get_rna_type(),
            module.IMPORTGIS_PG_layer_settings.bl_rna):
    assert rna.properties['ifcClass'].type == 'ENUM'

bpy.types.Scene.gis2bim_test_layer = bpy.props.PointerProperty(type=module.IMPORTGIS_PG_layer_settings)
try:
    layer = bpy.context.scene.gis2bim_test_layer
    assert layer.ifcClass == 'IfcBuildingElementProxy'
    layer.ifcClass = 'IfcWall'
    assert layer.ifcClass == 'IfcWall'
finally:
    del bpy.types.Scene.gis2bim_test_layer

try:
    import ifcopenshell
except ImportError:
    print('IFC_CLASS_SELECTION_OK (fallback classes; IfcOpenShell unavailable)')
else:
    module._ifc_class_items_cache.clear()
    for schema in ('IFC4', 'IFC2X3'):
        tool = SimpleNamespace(Ifc=SimpleNamespace(get=lambda: SimpleNamespace(schema_identifier=schema)))
        with patch.object(module, '_get_bonsai_tool', return_value=tool):
            items = module._ifc_class_items(None, None)
        names = {item[0] for item in items}
        assert {'IfcBuildingElementProxy', 'IfcWall', 'IfcSite'} <= names
        assert len(names) > 50
    print('IFC_CLASS_SELECTION_OK (IFC4 and IFC2X3)')
