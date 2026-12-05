"""Exercise the import dialog's CRS plan without a QGIS installation."""
import addon_utils
import bpy
import importlib
import pathlib
import sys
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
mod = importlib.import_module(root.name + '.operators.io_import_shp')
from pyproj import CRS
import ifcopenshell.util.unit

model = SimpleNamespace(schema='IFC4', by_type=lambda name: [])
tool = SimpleNamespace(Ifc=SimpleNamespace(get=lambda: model))
operator = SimpleNamespace(suggestedCRS='', projectCRS='', targetCRS='', crsPreview='',
    crsMatches='', overrideTarget=False, placementMode='MAP', confirmCRS=False)

@contextmanager
def reader(path):
    yield SimpleNamespace(shapeType=5)

with tempfile.TemporaryDirectory() as folder:
    shp = pathlib.Path(folder) / 'layer.shp'
    shp.with_suffix('.prj').write_text(CRS.from_epsg(25832).to_wkt('WKT1_ESRI'), encoding='utf-8')
    with patch.object(mod, '_get_bonsai_tool', return_value=tool), \
         patch.object(mod, '_direct_project_state', return_value=None), \
         patch.object(mod, '_ifc_project_origin'), \
         patch.object(mod, '_vector_reader', side_effect=reader), \
         patch.object(ifcopenshell.util.unit, 'calculate_unit_scale', return_value=1):
        mod._init_crs_dialog(operator, [str(shp)], bpy.context.scene)
        assert operator.suggestedCRS == 'EPSG:25832'
        target, sources = mod._ifc_crs_plan(operator, [str(shp)], bpy.context.scene)
        assert target == 'EPSG:25832' and sources[str(shp)] == target
        operator.overrideTarget = True
        operator.targetCRS = 'EPSG:32632'
        target, sources = mod._ifc_crs_plan(operator, [str(shp)], bpy.context.scene)
        assert target == 'EPSG:32632' and sources[str(shp)] == 'EPSG:25832'
print('SHAPEFILE_AUTO_CRS_OK')
