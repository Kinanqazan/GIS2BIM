"""Check Shapefile text is decoded and validated before import."""
import addon_utils
import bpy
import importlib
import pathlib
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
module = importlib.import_module(root.name + '.operators.io_import_shp')
shape = importlib.import_module(root.name + '.core.lib.shapefile')

with tempfile.TemporaryDirectory() as folder:
    filepath = pathlib.Path(folder) / 'layer.shp'
    with shape.Writer(str(filepath), shapeType=shape.POINT, encoding='cp1252') as writer:
        writer.field('name', 'C', 30)
        writer.point(1, 2)
        writer.record('Bäume')
    before = len(bpy.data.objects)
    try:
        bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=str(filepath), shpCRS='EPSG:25832')
    except RuntimeError as exc:
        assert 'Cannot read text' in str(exc)
    else:
        raise AssertionError('Undeclared non-UTF-8 text should be rejected')
    assert len(bpy.data.objects) == before
    filepath.with_suffix('.cpg').write_text('1252', encoding='ascii')
    with module._vector_reader(str(filepath)) as reader:
        assert reader.record(0)[0] == 'Bäume'
    module._validate_shapefile_text(str(filepath))

print('SHAPEFILE_TEXT_CHECK_OK')
