# <img src="icons/gis2bim.png" alt="" width="28" height="28"> GIS2BIM

Bring GIS data into Blender and create IFC elements for BIM workflows with [Bonsai](https://bonsaibim.org/). GIS2BIM is based on BlenderGIS.

![GIS2BIM menu in Blender](docs/images/gis2bim-menu.png)

## Features

- **GIS import:** Shapefiles, GeoJSON, GeoPackage layers, raster images, OpenStreetMap XML, and ASCII Grid files.
- **IFC assignment:** Choose an IFC class and transfer GIS attributes to IFC property sets.
- **Geometry:** Adjust elevation, extrusion, point markers, and 3D line thickness.
- **Coloring:** Apply random colors or compatible QGIS styles saved in a GeoPackage.
- **Maps and export:** Access online maps and data, and export Shapefiles.

GIS2BIM reads source coordinate systems when available. Depending on the data and IFC project, you may need to review or choose a projected target CRS.

## Installation

1. [Download GIS2BIM](https://github.com/Kinanqazan/GIS2BIM/releases/download/latest-build/GIS2BIM.zip).
2. In Blender, open **Edit → Preferences → Get Extensions**, choose **Install from Disk**, and select the ZIP.
3. Enable **GIS2BIM** and open its menu in the 3D Viewport.

The extension requires Blender 4.2–5.x. Install and enable [Bonsai](https://bonsaibim.org/) to create IFC elements.

## Import notes

The vector import dialog brings geometry, appearance, IFC, and coordinate settings together:

![Vector import settings in Blender](docs/images/vector-import-settings.png)

GeoPackage polygon holes and planar curves are supported. Curves are approximated with short straight segments; with **Separate objects** enabled, each feature remains one object. Measured (M) coordinates, non-planar circular arcs, and mixed point, line, and surface geometry within one IFC element are not yet supported.

See [IFC import details](IFC_IMPORT_FEATURE.md) for more information.
