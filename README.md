# GIS2BIM

GIS2BIM is a Blender add-on for importing GIS data and creating IFC elements for BIM workflows. It is based on the earlier BlenderGIS project, with a focus on GIS-to-BIM workflows.

![GIS2BIM vector layer import dialog](docs/images/shapefile-ifc-import.png)

## Features

- Import Shapefiles, GeoJSON, and GeoPackages, including multiple GeoPackage layers.
- Create IFC elements with Bonsai and transfer GIS attributes into IFC property sets. GeoPackage attribute groups are preserved as property sets.
- Configure IFC classes, names, elevations, extrusion, point markers, and colors. GeoPackage layers can use shared settings or individual overrides.
- Import georeferenced raster, OSM XML, and ESRI ASCII Grid data.

## Installation

1. Download the repository as a ZIP from [GitHub](https://github.com/Kinanqazan/GIS2BIM).
2. In Blender, open **Edit → Preferences → Add-ons → Install from Disk** and choose the ZIP.
3. Enable **GIS2BIM**. Its menu appears in the 3D Viewport.

For IFC features, install and enable [Bonsai](https://bonsaibim.org/). GIS imports can also be used without creating IFC elements.

## Compatibility

Blender 2.83 or newer is required. Blender versions above 5 are currently not supported.

For detailed IFC import and coordinate setup, see [IFC Import Feature](IFC_IMPORT_FEATURE.md).
