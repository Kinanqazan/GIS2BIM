"""Round-trip polygon-hole and curved-line features through a temporary IFC."""
import os
import math
import pathlib
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing

import addon_utils
import bpy

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
# Blender runs this test with factory settings. Bonsai's Windows startup tries
# to chmod bundled executables even though Windows does not need execute bits.
chmod = os.chmod
try:
    os.chmod = lambda *args, **kwargs: None
    assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
finally:
    os.chmod = chmod
assert addon_utils.enable(root.name, default_set=True)
import bonsai.tool as tool
import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import ifcopenshell.util.shape
from GIS2BIM.geoscene import GeoScene

assert bpy.ops.bim.create_project() == {'FINISHED'}
geo = GeoScene()
geo.crs = 'EPSG:3857'
geo.setOriginPrj(0, 0, synch=False)

def points(values):
    return struct.pack('<I', len(values)) + b''.join(struct.pack('<dd', *p) for p in values)

outer = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
hole = [(2, 2), (2, 4), (4, 4), (4, 2), (2, 2)]
polygon = b'\x01' + struct.pack('<II', 3, 2) + points(outer) + points(hole)
arc = b'\x01' + struct.pack('<I', 8) + points([(20, 0), (25, 5), (30, 0)])
point = b'\x01' + struct.pack('<Idd', 1, 40, 0)
line = b'\x01' + struct.pack('<I', 2) + points([(40, 2), (45, 2)])
mixed = b'\x01' + struct.pack('<II', 7, 3) + point + line + polygon
header = b'GP\x00\x01' + struct.pack('<i', 3857)

with tempfile.TemporaryDirectory() as folder:
    path = str(pathlib.Path(folder) / 'test.gpkg')
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''
            CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, srs_id INTEGER, geometry_type_name TEXT);
            CREATE TABLE gpkg_spatial_ref_sys (srs_id INTEGER, organization TEXT, organization_coordsys_id INTEGER);
            CREATE TABLE parcels (name TEXT, payload BLOB, geom BLOB);
            CREATE TABLE roads (name TEXT, geom BLOB);
            CREATE TABLE mixed (name TEXT, geom BLOB);
            INSERT INTO gpkg_geometry_columns VALUES ('parcels', 'geom', 3857, 'POLYGON');
            INSERT INTO gpkg_geometry_columns VALUES ('roads', 'geom', 3857, 'GEOMETRY');
            INSERT INTO gpkg_geometry_columns VALUES ('mixed', 'geom', 3857, 'GEOMETRY');
            INSERT INTO gpkg_spatial_ref_sys VALUES (3857, 'EPSG', 3857);
        ''')
        db.execute('INSERT INTO parcels VALUES (?, ?, ?)', ('parcel', bytes([0, 255]), header + polygon))
        db.execute('INSERT INTO roads VALUES (?, ?)', ('road', header + arc))
        db.execute('INSERT INTO mixed VALUES (?, ?)', ('mixed', header + mixed))
        db.commit()
    for layer, height in (('parcels', 5), ('roads', 0)):
        result = bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=path+'|layer='+layer,
            shpCRS='EPSG:3857', separateObjects=True, ifcClass='IfcBuildingElementProxy', manualExtrusion=height)
        assert result == {'FINISHED'}, (layer, result)
    model = tool.Ifc.get()
    elements = model.by_type('IfcBuildingElementProxy')
    assert len(elements) == 2, len(elements)
    for element in elements:
        assert element.Representation, element.Name
        psets = ifcopenshell.util.element.get_psets(element)
        assert psets['Pset_GIS_Attributes']['name'] in ('parcel', 'road'), psets
    objects_before = len(bpy.data.objects)
    try:
        bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=path+'|layer=mixed',
            shpCRS='EPSG:3857', separateObjects=True, ifcClass='IfcBuildingElementProxy')
    except RuntimeError as exc:
        assert 'IFC import of mixed geometry is not yet supported' in str(exc)
    else:
        raise AssertionError('Mixed IFC geometry should be rejected before importing')
    assert len(bpy.data.objects) == objects_before
    assert len(model.by_type('IfcBuildingElementProxy')) == 2
    before = set(bpy.data.objects)
    result = bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=path+'|layer=mixed',
        shpCRS='EPSG:3857', separateObjects=True, ifcClass='')
    assert result == {'FINISHED'}, result
    new_objects = set(bpy.data.objects) - before
    assert len(new_objects) == 1
    mesh = new_objects.pop().data
    assert mesh.polygons and any(edge.is_loose for edge in mesh.edges)
    connected = {index for edge in mesh.edges for index in edge.vertices}
    assert any(vertex.index not in connected for vertex in mesh.vertices)
    reopened = ifcopenshell.file.from_string(model.to_string())
    settings = ifcopenshell.geom.settings()
    settings.set('dimensionality', ifcopenshell.ifcopenshell_wrapper.CURVES_SURFACES_AND_SOLIDS)
    settings.set('use-world-coords', True)
    for element in reopened.by_type('IfcBuildingElementProxy'):
        geometry = ifcopenshell.geom.create_shape(settings, element)
        assert len(geometry.geometry.verts) > 0, element.Name
        name = ifcopenshell.util.element.get_psets(element)['Pset_GIS_Attributes']['name']
        if name == 'parcel':
            volume = ifcopenshell.util.shape.get_volume(geometry.geometry)
            assert abs(volume - 480) < 1e-4, volume
            assert ifcopenshell.util.element.get_psets(element)['Pset_GIS_Attributes']['payload'] == 'base64:AP8='
        else:
            xyz = geometry.geometry.verts
            xs, ys = xyz[0::3], xyz[1::3]
            assert abs(min(xs) - 20) < 1e-4 and abs(max(xs) - 30) < 1e-4, (min(xs), max(xs))
            assert abs(max(ys) - 5) < 1e-4, max(ys)
            assert len(xs) >= 180
            assert max(abs(math.hypot(x-25, y)-5) for x, y in zip(xs, ys)) < 1e-3
print('GEOPACKAGE_IFC_GEOMETRY_OK')
