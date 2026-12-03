import bpy, addon_utils, importlib, pathlib, sys, shutil, sqlite3, tempfile
from contextlib import closing
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import ifcopenshell
import bonsai.tool as tool
from ifcopenshell.util.element import get_psets
m=importlib.import_module(root.name+'.operators.io_import_shp')
source=root/'test-data'/'Autobahn1_KBS9933.gpkg'
with tempfile.NamedTemporaryFile(dir=root/'tests', suffix='.gpkg', delete=False) as fixture:
    copied=pathlib.Path(fixture.name)
try:
    shutil.copyfile(source,copied)
    with closing(sqlite3.connect(copied)) as db:
        db.execute("ALTER TABLE \"Autobahn1\" ADD COLUMN \"ExtraInfo\" TEXT DEFAULT 'keep this'")
        db.commit()
    assert bpy.ops.bim.create_project() == {'FINISHED'}
    ref=str(copied)+'|layer=Autobahn1'
    for include in (False,True):
        m._batch_files=[ref]
        result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT',
            assignIFC=True, separateObjects=True, includeGeoPackageFid=include)
        assert result=={'FINISHED'}, result
    model=ifcopenshell.file.from_string(tool.Ifc.get().to_string())
    elements=model.by_type('IfcBuildingElementProxy')
    assert len(elements)==2
    for element,include in zip(elements,(False,True)):
        props=get_psets(element)
        assert {'Allgemeine Informationen','Schutzgutbezogene Informationen','Pset_GIS_Attributes'} <= set(props), props
        ungrouped=props['Pset_GIS_Attributes']
        assert ungrouped['ExtraInfo']=='keep this', ungrouped
        assert ('fid' in ungrouped)==include, ungrouped
    print('GPKG_UNGROUPED_ATTRIBUTES_OK')
finally:
    copied.unlink(missing_ok=True)
