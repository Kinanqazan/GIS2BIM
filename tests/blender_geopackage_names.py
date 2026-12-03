import bpy, addon_utils, importlib, pathlib, sys
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=str(root/'test-data'/'Autobahn1_KBS9933.gpkg')
ref=path+'|layer=Autobahn1'
reader=m._vector_reader(ref)
assert list(reader.groups) == ['Allgemeine Informationen', 'Schutzgutbezogene Informationen']
assert bpy.ops.bim.create_project() == {'FINISHED'}
m._batch_files=[ref]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, psetName='Should not be used', useFieldName=True, fieldObjName='id')
assert result == {'FINISHED'}, result
entity=tool.Ifc.get().by_type('IfcBuildingElementProxy')[0]
properties=get_psets(entity)
assert set(properties) == set(reader.groups), properties
for name, fields in reader.groups.items():
    assert set(properties[name]) - {'id'} == set(fields) - {'id'}, properties[name]
assert properties['Allgemeine Informationen']['Projektnam'] == 'AutobahnA8'
assert 'fid' not in properties['Allgemeine Informationen']
assert 'fid' not in properties['Schutzgutbezogene Informationen']
print('GEOPACKAGE_EXACT_GROUP_NAMES_OK')
