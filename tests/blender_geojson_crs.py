import bpy, addon_utils, importlib, pathlib, sys
from types import SimpleNamespace
from unittest.mock import patch
root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
mod = importlib.import_module(root.name + '.operators.io_import_shp')
path = str(root / 'test-data' / 'Autobahn1_Fläche_geojson.geojson')
operator = SimpleNamespace(suggestedCRS='', projectCRS='', targetCRS='', crsPreview='', crsMatches='')
with patch.object(mod, '_get_bonsai_tool', return_value=None):
    mod._init_crs_dialog(operator, [path], bpy.context.scene)
assert operator.suggestedCRS == 'EPSG:5650', operator.suggestedCRS
assert operator.targetCRS == 'EPSG:5650'
with patch.object(mod, '_get_bonsai_tool', return_value=None), \
     patch.object(mod, '_inspect_vector_crs', return_value={'crs': {'type': 'NamedCRS', 'name': 'EPSG:4326'}, 'candidates': [('EPSG:4326',100)]}):
    operator = SimpleNamespace(suggestedCRS='', projectCRS='', targetCRS='', crsPreview='', crsMatches='')
    mod._init_crs_dialog(operator, [path], bpy.context.scene)
assert operator.suggestedCRS == '' and operator.targetCRS == ''
print('GEOJSON_CRS_SUGGESTION_OK')
