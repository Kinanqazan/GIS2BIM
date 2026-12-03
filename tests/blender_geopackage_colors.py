import bpy, addon_utils, importlib, pathlib, sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root.parent))
assert addon_utils.enable('bl_ext.blender_org.bonsai', default_set=True)
assert addon_utils.enable(root.name, default_set=True)
import ifcopenshell
import bonsai.tool as tool
module = importlib.import_module(root.name + '.operators.io_import_shp')
path = str(root / 'test-data' / 'Autobahn1_KBS9933.gpkg')
colors = {'Autobahn1': (231,113,72), 'Autobahn1_Linie': (213,180,60), 'Autobahn1_Punkt': (190,207,80)}
for layer, rgb in colors.items():
    parsed = module.geopackage_layer_color(path + '|layer=' + layer)
    assert all(abs(a - b / 255) < 1e-8 for a, b in zip(parsed, rgb)), (layer, parsed)
assert bpy.ops.bim.create_project() == {'FINISHED'}
module._batch_files = [path+'|layer='+layer for layer in colors]
result=bpy.ops.importgis.shapefile_batch_props_dialog('EXEC_DEFAULT', assignIFC=True,
    separateObjects=True, pointMarkers=True, useRandomColor=True, colorSource='QGIS')
assert result == {'FINISHED'}, result
model=tool.Ifc.get()
elements=model.by_type('IfcBuildingElementProxy')
assert len(elements)==8
for element in elements:
    obj=tool.Ifc.get_object(element)
    name=next(name for name in sorted(colors, key=len, reverse=True) if obj.name.split('/')[-1].startswith(name))
    expected=colors[name]
    material=obj.data.materials[0]
    assert all(abs(a-b/255)<1e-6 for a,b in zip(material.diffuse_color,expected)), (obj.name, name, expected, tuple(material.diffuse_color))
    items=[item for rep in element.Representation.Representations if rep.RepresentationIdentifier=='Body' for item in rep.Items]
    assert any(item.StyledByItem for item in items), obj.name
restored=ifcopenshell.file.from_string(model.to_string())
styles=restored.by_type('IfcSurfaceStyleShading')
actual={(round(s.SurfaceColour.Red*255), round(s.SurfaceColour.Green*255), round(s.SurfaceColour.Blue*255)) for s in styles}
assert set(colors.values()) <= actual, actual
print('GPKG_QGIS_COLORS_OK')
