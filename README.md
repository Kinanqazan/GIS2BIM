# GIS2BIM

GIS2BIM is a Blender add-on for importing GIS data into BIM workflows. With [Bonsai](https://bonsaibim.org/), it can create IFC elements and transfer GIS attributes into IFC property sets. GIS2BIM is based on BlenderGIS.

![GIS2BIM menu in Blender](docs/images/gis2bim-menu.png)

## Features

- Import Shapefiles, GeoJSON, and GeoPackage feature layers.
- Import georeferenced raster images, OpenStreetMap XML, and ASCII Grid files.
- Choose an IFC class, set elevation and extrusion, and create separate objects with their source attributes.
- Apply random colors or compatible QGIS colors saved in a GeoPackage.
- Use online maps and data, or export Shapefiles.

GeoPackage polygon holes and planar curves are supported. Curves are approximated with short straight segments; with **Separate objects** enabled, each feature remains one object. Measured (M) coordinates, non-planar circular arcs, and mixed point, line, and surface geometry within one IFC element are not yet supported.

GIS2BIM reads source coordinate systems when available. Depending on the data and IFC project, you may need to review or choose a projected target CRS. See [IFC Import Feature](IFC_IMPORT_FEATURE.md) for details.

## Installation

1. Download the [GIS2BIM extension ZIP](dist/gis2bim-1.0.0.zip).
2. In Blender, open **Edit → Preferences → Get Extensions**, choose **Install from Disk**, and select the ZIP.
3. Enable **GIS2BIM** and open its menu in the 3D Viewport.

The extension requires Blender 4.2–5.x. Install and enable [Bonsai](https://bonsaibim.org/) to create IFC elements.
