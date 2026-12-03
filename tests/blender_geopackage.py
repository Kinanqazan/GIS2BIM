import bpy, addon_utils, importlib, pathlib, sys
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=str(root/'test-data'/'Autobahn1_KBS5650.gpkg')
ref=path+'|layer=Autobahn1_Linie_KBS5650'
r=m._vector_reader(ref)
assert r.groups == {'Allgemeine': ['Projektnam','Abschnitt'], 'Schutzgutbezogen': ['id','SG-TYP','Länge']}
assert r.numRecords == 2 and r.source_crs == 'EPSG:5650'
assert bpy.ops.bim.create_project() == {'FINISHED'}
m._batch_files=[ref]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, psetName='Other GIS')
assert result == {'FINISHED'}, result
model=tool.Ifc.get()
assert model.by_type('IfcProjectedCRS')[0].Name == 'EPSG:5650'
elements=model.by_type('IfcBuildingElementProxy')
assert len(elements)==2, len(elements)
for e in elements:
    props=get_psets(e)
    assert set(props) == {'Allgemeine', 'Schutzgutbezogen'}, props
    assert {'Projektnam','Abschnitt'} <= set(props['Allgemeine']), props
    assert {'id','SG-TYP','Länge'} <= set(props['Schutzgutbezogen']), props
ungrouped_ref=path+'|layer=2026_06_10_A8o_EA2_Untersuchungsgebiet'
assert not m._vector_reader(ungrouped_ref).groups
m._batch_files=[ungrouped_ref]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, psetName='Previously selected name')
assert result == {'FINISHED'}, result
elements=model.by_type('IfcBuildingElementProxy')
assert len(elements)==3
props=get_psets(elements[-1])
assert set(props) == {'Pset_GIS_Attributes'}, props
print('GEOPACKAGE_IFC_GROUPS_OK')
