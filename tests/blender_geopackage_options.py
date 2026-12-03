import bpy,addon_utils,importlib,pathlib,sys
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable(root.name,default_set=True)
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=str(root/'test-data'/'Autobahn1_KBS9933.gpkg')
for layer, in m.geopackage_layers(path):
 r=m._vector_reader(path+'|layer='+layer)
 print('OK',layer,r.numRecords,r.groups)
scene=importlib.import_module(root.name+'.geoscene').GeoScene()
scene.crs='EPSG:9933'
scene.setOriginPrj(3537000,5429000,synch=False)
ref=path+'|layer=Autobahn1_Punkt'
m._batch_files=[ref]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT',assignIFC=False,separateObjects=True,pointMarkers=True,useFieldName=True,fieldObjName='SG-TYP',useRandomColor=True,fieldColorName='SG-TYP')
assert result=={'FINISHED'}
print('GEOPACKAGE_OPTIONS_OK')
