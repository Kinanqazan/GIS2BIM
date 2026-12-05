"""A GeoPackage containing polygon holes must open its options."""
import addon_utils
import bpy
import importlib
import pathlib
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
module = importlib.import_module(root.name + '.operators.io_import_shp')

def ring(points):
    return struct.pack('<I', len(points)) + b''.join(struct.pack('<dd', *point) for point in points)

outer = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
hole = [(2, 2), (2, 4), (4, 4), (4, 2), (2, 2)]
wkb = b'\x01' + struct.pack('<II', 3, 2) + ring(outer) + ring(hole)
blob = b'GP\x00\x01' + struct.pack('<i', 4326) + wkb

class Settings(list):
    def add(self):
        item = SimpleNamespace(enabled=True)
        self.append(item)
        return item

with tempfile.TemporaryDirectory() as folder:
    path = str(pathlib.Path(folder) / 'test.gpkg')
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''
            CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT, min_x REAL, min_y REAL, max_x REAL, max_y REAL);
            CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, srs_id INTEGER, geometry_type_name TEXT);
            CREATE TABLE gpkg_spatial_ref_sys (srs_id INTEGER, organization TEXT, organization_coordsys_id INTEGER);
            CREATE TABLE geometry1 (id INTEGER, geom BLOB);
            INSERT INTO gpkg_contents VALUES ('geometry1', 'features', -7.61, 39.23, -7.21, 39.50);
            INSERT INTO gpkg_geometry_columns VALUES ('geometry1', 'geom', 4326, 'GEOMETRY');
            INSERT INTO gpkg_spatial_ref_sys VALUES (4326, 'EPSG', 4326);
        ''')
        db.execute('INSERT INTO geometry1 VALUES (?, ?)', (1, blob))
        db.commit()
    with patch.object(module, '_show_geopackage_import_options', return_value={'RUNNING_MODAL'}) as show:
        assert bpy.ops.importgis.geopackage_select('EXEC_DEFAULT', filepath=path) == {'FINISHED'}
        show.assert_called_once()
    assert module._batch_files == [path + '|layer=geometry1']
    reader = module._vector_reader(module._batch_files[0])
    assert reader.records[0][0].polygon_groups == [[0, 1]]
    dialog = SimpleNamespace(separateObjects=False, pointMarkers=False, layerSettings=Settings(),
        ifcClass='IfcBuildingElementProxy', pointMarkerDiameter=1, report=lambda *args: None)
    context = SimpleNamespace(scene=bpy.context.scene,
        window_manager=SimpleNamespace(invoke_props_dialog=lambda operator, width: {'RUNNING_MODAL'}))
    with patch.object(module, '_init_crs_dialog'), patch.object(module, '_init_extrusion_choice'):
        assert module.IMPORTGIS_OT_shapefile_batch_props_dialog.invoke(dialog, context, None) == {'RUNNING_MODAL'}
    assert len(dialog.layerSettings) == 1 and dialog.layerSettings[0].enabled
    assert dialog.pointMarkers is True and dialog.layerSettings[0].pointMarkers is True
    crs_dialog = SimpleNamespace(suggestedCRS='', projectCRS='', targetCRS='', crsPreview='', crsMatches='')
    with patch.object(module, '_get_bonsai_tool', return_value=None):
        module._init_crs_dialog(crs_dialog, module._batch_files, bpy.context.scene)
    assert crs_dialog.suggestedCRS == 'EPSG:32629'
    assert crs_dialog.targetCRS == 'EPSG:32629'
    crs_dialog.overrideTarget = False
    crs_dialog.layerSettings = dialog.layerSettings
    assert module._selected_ifc_crs(crs_dialog) == 'EPSG:32629'
    dialog.layerSettings[0].enabled = False
    assert module._selected_layer_files(module._batch_files, dialog.layerSettings) == []
    assert module._selected_ifc_crs(crs_dialog) == ''
    dialog.layerSettings[0].enabled = True
    assert module._selected_layer_files(module._batch_files, dialog.layerSettings) == module._batch_files
    geoscene = importlib.import_module(root.name + '.geoscene').GeoScene()
    geoscene.crs = 'EPSG:4326'
    geoscene.setOriginPrj(0, 0, synch=False)
    result = bpy.ops.importgis.shapefile_batch_props_dialog(
        'EXEC_DEFAULT', assignIFC=False, separateObjects=True, perLayerSettings=False,
        layerSettings=[{'name': 'geometry1', 'filepath': module._batch_files[0], 'enabled': True,
            'showOverrides': False, 'overrideIfc': False, 'overrideName': False,
            'overrideExtrusion': True, 'overrideMarkers': False, 'overrideMarkerDiameter': False,
            'overrideColor': False, 'ifcClass': 'IfcBuildingElementProxy', 'ifcPredefinedType': '',
            'ifcUserDefinedType': '', 'nameField': '__DEFAULT__', 'extrusionMode': 'MANUAL',
            'extrusionField': 'id', 'manualExtrusion': 2.0, 'extrusionAxis': 'Z',
            'pointMarkers': False, 'pointMarkerDiameter': 1.0, 'colorMode': 'NONE', 'colorField': 'id'}],
        vertsElevSource='MANUAL', useVerticalGap=False, useRandomColor=False, useFieldExtrude=False)
    assert result == {'FINISHED'}, result
    obj = bpy.context.active_object
    heights = [vertex.co.z for vertex in obj.data.vertices]
    assert abs(max(heights) - min(heights) - 2) < 1e-5, heights
print('GEOPACKAGE_LAYER_PICKER_OK')
