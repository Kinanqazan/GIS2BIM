"""Import one polygon with a hole, both flat and extruded."""
import addon_utils
import bmesh
import bpy
import importlib
import pathlib
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
geo = importlib.import_module(root.name + '.geoscene').GeoScene()
geo.crs = 'EPSG:3857'
geo.setOriginPrj(0, 0, synch=False)

def ring(points):
    return struct.pack('<I', len(points)) + b''.join(struct.pack('<dd', *point) for point in points)

outer = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
hole = [(2, 2), (2, 4), (4, 4), (4, 2), (2, 2)]
wkb = b'\x01' + struct.pack('<II', 3, 2) + ring(outer) + ring(hole)
blob = b'GP\x00\x01' + struct.pack('<i', 3857) + wkb

with tempfile.TemporaryDirectory() as folder:
    path = str(pathlib.Path(folder) / 'test.gpkg')
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''
            CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, srs_id INTEGER, geometry_type_name TEXT);
            CREATE TABLE gpkg_spatial_ref_sys (srs_id INTEGER, organization TEXT, organization_coordsys_id INTEGER);
            CREATE TABLE parcels (id INTEGER, geom BLOB);
            INSERT INTO gpkg_geometry_columns VALUES ('parcels', 'geom', 3857, 'POLYGON');
            INSERT INTO gpkg_spatial_ref_sys VALUES (3857, 'EPSG', 3857);
        ''')
        db.execute('INSERT INTO parcels VALUES (?, ?)', (1, blob))
        db.commit()
    for height in (0, 5):
        before = set(bpy.data.objects)
        result = bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=path+'|layer=parcels',
            shpCRS='EPSG:3857', separateObjects=True, ifcClass='', manualExtrusion=height)
        assert result == {'FINISHED'}, result
        created = set(bpy.data.objects) - before
        assert len(created) == 1, len(created)
        obj = created.pop()
        top = sum(face.area for face in obj.data.polygons if face.normal.z > 0.9)
        assert abs(top - 96) < 1e-5, top
        if height:
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            assert all(len(edge.link_faces) == 2 for edge in bm.edges), 'Extrusion must be a closed solid'
            bm.free()
print('GEOPACKAGE_HOLES_OK')
