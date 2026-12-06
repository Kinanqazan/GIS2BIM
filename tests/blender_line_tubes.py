"""Check compact 3D line geometry and an IFC round trip."""
import os
import sys
import tempfile
from pathlib import Path

import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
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
import ifcopenshell.util.shape
from GIS2BIM.core.lib import shapefile
from GIS2BIM.geoscene import GeoScene

assert bpy.ops.bim.create_project() == {'FINISHED'}
scene = GeoScene()
scene.crs = 'EPSG:3857'
scene.setOriginPrj(0, 0, synch=False)
with tempfile.TemporaryDirectory() as folder:
    path = str(Path(folder) / 'line.shp')
    with shapefile.Writer(path, shapeType=shapefile.POLYLINEZ) as writer:
        writer.field('name', 'C')
        writer.linez([[(0, 0, 2), (10, 0, 2), (10, 0, 2), (10, 10, 2)]])
        writer.record('road')
    result = bpy.ops.importgis.shapefile('EXEC_DEFAULT', filepath=path, shpCRS='EPSG:3857',
        elevSource='GEOM', separateObjects=True, ifcClass='IfcBuildingElementProxy',
        lineTubes=True, lineDiameter=0.2)
    assert result == {'FINISHED'}, result
    obj = bpy.context.active_object
    assert len(obj.data.vertices) == 18, len(obj.data.vertices)
    # Bonsai triangulates the mesh during IFC assignment.
    assert len(obj.data.polygons) <= 32, len(obj.data.polygons)
    model = ifcopenshell.file.from_string(tool.Ifc.get().to_string())
    element = model.by_type('IfcBuildingElementProxy')[0]
    settings = ifcopenshell.geom.settings()
    settings.set('use-world-coords', True)
    geometry = ifcopenshell.geom.create_shape(settings, element).geometry
    assert len(geometry.faces) > 0
    assert ifcopenshell.util.shape.get_volume(geometry) > 0
    zs = geometry.verts[2::3]
    assert abs((min(zs) + max(zs)) / 2 - 2) < 1e-4
print('LINE_TUBES_OK')
