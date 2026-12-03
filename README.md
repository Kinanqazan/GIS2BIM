# GIS2BIM

GIS2BIM is a Blender add-on for bringing GIS data into BIM workflows. It can import spatial data, create IFC elements through Bonsai, and carry GIS attributes into IFC property sets. The project is based on the earlier BlenderGIS tool and is now focused on GIS-to-BIM workflows.

## Import menu

In Blender's 3D Viewport, open **GIS2BIM → Import** and choose a file format.

![GIS2BIM import menu in Blender](docs/images/gis2bim-import-menu.png)

## Supported formats

### Vector data

- **Shapefile** (`.shp`) and **GeoJSON** (`.geojson`, `.json`): import one or more files, including points, lines, and polygons.
- **GeoPackage** (`.gpkg`): import all feature layers or select an individual layer. General settings apply across layers, with optional per-layer overrides.

The vector import options include feature elevation, manual or attribute-based extrusion, point markers, object naming, separate objects, and color assignment. GeoPackage layers can use random colors from an attribute or a saved QGIS layer color.

When QGIS attribute groups are saved in a GeoPackage layer, GIS2BIM imports each group as an IFC property set with its original name. Ungrouped fields are placed in `Pset_GIS_Attributes`.

### Other GIS data

The import menu also supports georeferenced raster images (`.tif`, `.jpg`, `.jp2`, `.png`), OpenStreetMap XML (`.osm`), and ESRI ASCII Grid (`.asc`).

## IFC workflow

Install and enable [Bonsai](https://bonsaibim.org/) to create IFC elements. In the vector import dialog, enable **Create IFC elements** to choose an IFC class and optional predefined or user-defined types. Use **Separate objects** to create individual objects with their source attributes. Colors can be assigned to Blender materials and IFC surface styles.

GIS geometry can also be imported without creating IFC elements. Source CRS information is read from the GIS data when available and shown for review. A projected target CRS may be needed for georeferenced IFC placement, depending on the source and active IFC project.

![GIS2BIM vector import settings](docs/images/shapefile-ifc-import.png)

*The vector import dialog includes geometry, IFC, color, and coordinate settings.*

For detailed IFC placement and coordinate setup, see [IFC Import Feature](IFC_IMPORT_FEATURE.md).

## Installation

1. Download this repository as a ZIP from [GitHub](https://github.com/Kinanqazan/GIS2BIM).
2. In Blender, open **Edit → Preferences → Add-ons → Install from Disk** and select the ZIP.
3. Enable **GIS2BIM**. Open the **GIS2BIM** menu in the 3D Viewport to start importing.

Blender 2.83 or newer is required. Blender versions above 5 are currently not supported. Bonsai is required only for IFC features.
