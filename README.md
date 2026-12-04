# GIS2BIM

GIS2BIM is a Blender add-on for bringing GIS data into BIM workflows. It can import spatial data, create IFC elements through Bonsai, and carry GIS attributes into IFC property sets. The project is based on the earlier BlenderGIS tool and is now focused on GIS-to-BIM workflows.

## Import menu

In Blender's 3D Viewport, open **GIS2BIM** and choose **Import Shapefile / GeoJSON** or **Import GeoPackage**. Raster, OpenStreetMap, and ASCII Grid imports are under **Other file formats**.

## Supported formats

### Vector data

- **Shapefile** (`.shp`) and **GeoJSON** (`.geojson`, `.json`): import one or more files, including points, lines, and polygons.
- **GeoPackage** (`.gpkg`): select feature layers in the import settings. General settings apply across layers, with optional per-layer overrides. Polygon holes and curved geometries are not currently supported.

The vector import options include feature elevation, manual or attribute-based extrusion, point markers, object naming, separate objects, and color assignment. GeoPackage layers can use random colors from an attribute or a saved QGIS layer color.

When QGIS attribute groups are saved in a GeoPackage layer, GIS2BIM imports each group as an IFC property set with its original name. Ungrouped fields are placed in `Pset_GIS_Attributes`.

### Other GIS data

The import menu also supports georeferenced raster images (`.tif`, `.jpg`, `.jp2`, `.png`), OpenStreetMap XML (`.osm`), and ESRI ASCII Grid (`.asc`).

## IFC workflow

Install and enable [Bonsai](https://bonsaibim.org/) to create IFC elements. In the vector import dialog, enable **Create IFC elements** and select an IFC class. Use **Separate objects** to create individual objects with their source attributes. Colors can be assigned to Blender materials and IFC surface styles.

GIS geometry can also be imported without creating IFC elements. Source CRS information is read from the GIS data when available and shown for review. A projected target CRS may be needed for georeferenced IFC placement, depending on the source and active IFC project.

For WGS 84 latitude/longitude data, GIS2BIM suggests a UTM target when the full layer extent fits within one UTM zone. Review the suggestion against the project's requirements and confirm the coordinate conversion; choose a different target if needed. If no unambiguous suggestion is possible, enter the project's projected CRS.

The **QGIS layer color** option requires a compatible QGIS style saved inside the GeoPackage for each selected layer. If a layer has no saved style, turn off **Apply colors** or choose **Random by attribute**.

![GIS2BIM vector import settings](docs/images/shapefile-ifc-import.png)

*The vector import dialog includes geometry, IFC, color, and coordinate settings.*

For detailed IFC placement and coordinate setup, see [IFC Import Feature](IFC_IMPORT_FEATURE.md).

## Installation

For Blender 4.2 and newer, build the extension ZIP with Blender's `--command extension build` and install the resulting ZIP using **Install from Disk** in Blender's Extensions preferences. Enable **GIS2BIM** and open its menu in the 3D Viewport to start importing.

The legacy add-on supports Blender 2.83 and newer, but CRS detection and conversion require pyproj or a compatible QGIS/PROJ installation. Blender versions above 5 are currently not supported. Bonsai is required only for IFC features. An installed extension is a copy; a development link to the source folder is a separate legacy installation.

For a linked development checkout, install the matching bundled wheel into `.deps/<Python cache tag>` using Blender's Python. For example, on Windows with Blender 5.2:

```powershell
& 'C:\Program Files\Blender Foundation\Blender 5.2\5.2\python\bin\python.exe' -m pip install --no-index --find-links wheels --target .deps\cpython-313 pyproj==3.7.2
```
