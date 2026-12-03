import bpy, addon_utils, importlib, pathlib, sys
from collections import Counter
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=str(root/'test-data'/'Autobahn1_KBS9933.gpkg')
refs=[path+'|layer='+layer for layer in ('Autobahn1','Autobahn1_Linie','Autobahn1_Punkt')]
settings=[
 dict(name='area', filepath=refs[0], overrideIfc=True, overrideName=True, overrideExtrusion=True, overrideColor=True, ifcClass='IfcBuildingElementProxy', nameField='id', extrusionMode='MANUAL', manualExtrusion=2.0, colorMode='QGIS'),
 dict(name='lines', filepath=refs[1], overrideIfc=True, overrideName=True, overrideExtrusion=True, overrideColor=True, ifcClass='IfcWall', nameField='id', extrusionMode='MANUAL', manualExtrusion=4.0, colorMode='RANDOM', colorField='SG-TYP'),
 dict(name='points', filepath=refs[2], overrideIfc=True, overrideName=True, overrideMarkers=True, overrideMarkerDiameter=True, overrideColor=True, ifcClass='IfcBuildingElementProxy', nameField='id', pointMarkers=True, pointMarkerDiameter=3.0, colorMode='QGIS')]
for item in settings:
    defaults = dict(enabled=True, showOverrides=False, overrideIfc=False, overrideName=False,
        overrideExtrusion=False, overrideMarkers=False, overrideMarkerDiameter=False, overrideColor=False, ifcPredefinedType='', ifcUserDefinedType='',
        extrusionMode='NONE', extrusionField='id', manualExtrusion=0.0, extrusionAxis='Z',
        pointMarkers=False, pointMarkerDiameter=1.0, colorMode='NONE', colorField='id')
    for key, value in defaults.items():
        item.setdefault(key, value)
assert bpy.ops.bim.create_project() == {'FINISHED'}
m._batch_files=refs
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, perLayerSettings=True, layerSettings=settings)
assert result == {'FINISHED'}, result
model=tool.Ifc.get()
assert len(model.by_type('IfcWall'))==2
assert len(model.by_type('IfcBuildingElementProxy'))==6
for layer, expected_count in [('Autobahn1',1),('Autobahn1_Linie',2),('Autobahn1_Punkt',5)]:
    objects=bpy.data.collections[layer].objects
    assert len(objects)==expected_count, (layer,len(objects))
    for obj in objects:
        z=[v.co.z+obj.location.z for v in obj.data.vertices]
        expected={'Autobahn1':2, 'Autobahn1_Linie':4, 'Autobahn1_Punkt':3}[layer]
        assert abs(max(z)-min(z)-expected)<1e-4, (layer,min(z),max(z))
        assert obj.data.materials, layer
settings[0]['enabled'] = False
settings[2]['enabled'] = False
m._batch_files=refs
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, perLayerSettings=True, layerSettings=settings)
assert result == {'FINISHED'}, result
assert len(model.by_type('IfcWall')) == 4
assert len(model.by_type('IfcBuildingElementProxy')) == 6
print('GPKG_PER_LAYER_SETTINGS_OK')
