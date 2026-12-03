import bpy, addon_utils, importlib, pathlib, sys, shutil, sqlite3, tempfile
from contextlib import closing
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
m=importlib.import_module(root.name+'.operators.io_import_shp')
path=root/'test-data'/'Autobahn1_KBS9933.gpkg'
with tempfile.NamedTemporaryFile(dir=root/'tests', suffix='.gpkg', delete=False) as fixture:
    copied=pathlib.Path(fixture.name)
try:
    shutil.copyfile(path,copied)
    with closing(sqlite3.connect(copied)) as db:
        db.execute("UPDATE layer_styles SET styleQML=replace(styleQML, 'type=\"singleSymbol\"', 'type=\"categorizedSymbol\"') WHERE f_table_name='Autobahn1_Punkt'")
        db.commit()
    refs=[str(copied)+'|layer=Autobahn1',str(copied)+'|layer=Autobahn1_Punkt']
    before=set(bpy.data.objects.keys())
    m._batch_files=refs
    try:
        bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=False,
            separateObjects=True, useRandomColor=True, colorSource='QGIS')
    except RuntimeError as exc:
        assert 'single-symbol' in str(exc), exc
    else:
        raise AssertionError('Unsupported categorized style must stop the import')
    assert set(bpy.data.objects.keys()) == before
    print('GPKG_UNSUPPORTED_STYLE_PREFLIGHT_OK')
finally:
    copied.unlink(missing_ok=True)
