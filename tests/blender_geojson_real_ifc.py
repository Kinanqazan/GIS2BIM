import bpy, addon_utils, importlib, pathlib, sys
from types import SimpleNamespace
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=str(root/'test-data'/'Autobahn1_Fläche_geojson.geojson')
assert bpy.ops.bim.create_project() == {'FINISHED'}
state=SimpleNamespace(suggestedCRS='', projectCRS='', targetCRS='', crsPreview='', crsMatches='')
m._init_crs_dialog(state,[path],bpy.context.scene)
assert state.suggestedCRS == 'EPSG:5650'
m._batch_files=[path]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT',assignIFC=True,
    separateObjects=True,
    useFieldName=True, fieldObjName='id', useFieldExtrude=True,
    fieldExtrudeName='__MANUAL__', manualExtrusion=5.97)
assert result == {'FINISHED'},result
model=tool.Ifc.get()
assert model.by_type('IfcProjectedCRS')[0].Name == 'EPSG:5650'
entity=next(e for e in model.by_type('IfcElement') if e.Name == '1')
assert get_psets(entity)['Pset_GIS_Attributes']['Projektnam'] == 'AutobahnA8'
print('REAL_GEOJSON_IFC_IMPORT_OK')
