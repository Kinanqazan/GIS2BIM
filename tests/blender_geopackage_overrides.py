import bpy, addon_utils, importlib, pathlib, sys, shutil, tempfile
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=root/'test-data'/'Autobahn1_KBS9933.gpkg'
with tempfile.NamedTemporaryFile(dir=root/'tests', suffix='.gpkg', delete=False) as fixture:
    copied=pathlib.Path(fixture.name)
try:
    shutil.copyfile(path,copied)
    refs=[str(path)+'|layer=Autobahn1_Punkt',str(copied)+'|layer=Autobahn1_Punkt']
    base=dict(enabled=True,showOverrides=False,overrideIfc=False,overrideName=False,
        overrideExtrusion=False,overrideMarkers=False,overrideMarkerDiameter=False,
        overrideColor=False,ifcClass='IfcWall',ifcPredefinedType='',ifcUserDefinedType='',
        nameField='__DEFAULT__',extrusionMode='NONE',extrusionField='id',
        manualExtrusion=0.0,extrusionAxis='Z',pointMarkers=False,pointMarkerDiameter=1.0,
        colorMode='NONE',colorField='id')
    configs=[dict(base,name='first',filepath=refs[0]),
             dict(base,name='second',filepath=refs[1],overrideMarkerDiameter=True,pointMarkerDiameter=5.0)]
    scene=importlib.import_module(root.name+'.geoscene').GeoScene()
    scene.crs='EPSG:9933'
    scene.setOriginPrj(3537000,5429000,synch=False)
    m._batch_files=refs
    result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT',assignIFC=False,
        separateObjects=True,perLayerSettings=True,layerSettings=configs,
        pointMarkers=True,pointMarkerDiameter=3.0,useFieldExtrude=False,useVerticalGap=False,
        useRandomColor=True,colorSource='QGIS')
    assert result=={'FINISHED'},result
    for name,diameter in (('Autobahn1_Punkt',3),('Autobahn1_Punkt.001',5)):
        objects=bpy.data.collections[name].objects
        assert len(objects)==5,(name,len(objects))
        for obj in objects:
            z=[v.co.z+obj.location.z for v in obj.data.vertices]
            assert abs(max(z)-min(z)-diameter)<1e-4,(name,z)
            assert obj.data.materials and abs(obj.data.materials[0].diffuse_color[0]-190/255)<1e-5
    print('GPKG_INHERITED_MARKER_OVERRIDE_OK')
finally:
    copied.unlink(missing_ok=True)
