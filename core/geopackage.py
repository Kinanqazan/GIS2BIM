"""Read GeoPackage feature layers and QGIS attribute form groups."""
from contextlib import closing
import os
import sqlite3
import struct
import xml.etree.ElementTree as ET
from functools import lru_cache

from .geojson import GeoJSONReader, _shape
from .curve_geometry import linearize_curves

SEPARATOR = '|layer='


class NoGeometryError(ValueError):
    """A registered GeoPackage feature layer contains no usable geometries."""


def split_layer(path):
    return os.fspath(path).split(SEPARATOR, 1)


def is_geopackage(path):
    return split_layer(path)[0].lower().endswith('.gpkg')


def connect(path):
    from pathlib import Path
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def layers(path):
    with closing(connect(path)) as db:
        return db.execute("SELECT table_name FROM gpkg_contents WHERE data_type='features' ORDER BY table_name").fetchall()


def layer_bounds(reference):
    """Return the stored feature-layer extent, if the package provides one."""
    parts = split_layer(reference)
    if len(parts) != 2:
        return None
    with closing(connect(parts[0])) as db:
        try:
            row = db.execute('SELECT min_x, min_y, max_x, max_y FROM gpkg_contents WHERE table_name=?',
                             (parts[1],)).fetchone()
        except sqlite3.OperationalError:
            return None
    return tuple(row) if row and all(value is not None for value in row) else None


@lru_cache(maxsize=32)
def _layer_metadata(path, layer, mtime_ns, size):
    with closing(connect(path)) as db:
        row = db.execute('SELECT column_name,srs_id,geometry_type_name FROM gpkg_geometry_columns WHERE table_name=?', (layer,)).fetchone()
        if row is None:
            raise ValueError('GeoPackage feature layer not found: ' + layer)
        geom_column, srs_id, geometry_type = row
        crs = db.execute('SELECT organization,organization_coordsys_id FROM gpkg_spatial_ref_sys WHERE srs_id=?', (srs_id,)).fetchone()
        if not crs or crs[0].upper() != 'EPSG' or crs[1] <= 0:
            raise ValueError('GeoPackage layer requires a named EPSG coordinate system')
        quoted = '"' + layer.replace('"', '""') + '"'
        columns = db.execute('PRAGMA table_info(' + quoted + ')').fetchall()
        fields = [(col[1], 'N' if any(t in col[2].upper() for t in ('INT', 'REAL', 'FLOAT', 'DOUBLE', 'NUMERIC', 'DECIMAL', 'BOOL')) else 'C') for col in columns if col[1] != geom_column]
        return {'source_crs': 'EPSG:' + str(crs[1]), 'geometry_type': geometry_type.upper(), 'fields': fields}


def layer_metadata(reference):
    parts = split_layer(reference)
    if len(parts) != 2:
        raise ValueError('Choose a GeoPackage layer')
    stat = os.stat(parts[0])
    return _layer_metadata(parts[0], parts[1], stat.st_mtime_ns, stat.st_size)


def _wkb(data, offset):
    if data[offset] not in (0, 1):
        raise ValueError('Invalid GeoPackage WKB byte order')
    endian = '<' if data[offset] == 1 else '>'
    kind = struct.unpack_from(endian + 'I', data, offset + 1)[0]
    offset += 5
    if kind // 1000 in (2, 3):
        raise ValueError('Measured (M) coordinates are not yet supported without losing their measure values')
    dimensions = 2 + (kind // 1000 in (1, 3)) + (kind // 1000 in (2, 3))
    has_z = kind // 1000 in (1, 3)
    kind %= 1000

    def integer():
        nonlocal offset
        value = struct.unpack_from(endian + 'I', data, offset)[0]
        offset += 4
        return value

    def point():
        nonlocal offset
        values = struct.unpack_from(endian + 'd' * dimensions, data, offset)
        offset += 8 * dimensions
        return list(values[:3] if has_z else values[:2])

    def points():
        return [point() for _ in range(integer())]

    if kind == 1:
        return {'type': 'Point', 'coordinates': point()}, offset
    if kind == 2:
        return {'type': 'LineString', 'coordinates': points()}, offset
    if kind == 8:
        return {'type': 'CircularString', 'coordinates': points()}, offset
    if kind == 3:
        return {'type': 'Polygon', 'coordinates': [points() for _ in range(integer())]}, offset
    if kind in (4, 5, 6):
        result = []
        expected = {4: 'Point', 5: 'LineString', 6: 'Polygon'}[kind]
        for _ in range(integer()):
            item, offset = _wkb(data, offset)
            if item['type'] != expected:
                raise ValueError('Unexpected GeoPackage multipart geometry')
            result.append(item['coordinates'])
        return {'type': 'Multi' + expected, 'coordinates': result}, offset
    if kind in (7, 9, 10, 11, 12):
        name, allowed = {
            7: ('GeometryCollection', None),
            9: ('CompoundCurve', {'LineString', 'CircularString'}),
            10: ('CurvePolygon', {'LineString', 'CircularString', 'CompoundCurve'}),
            11: ('MultiCurve', {'LineString', 'CircularString', 'CompoundCurve'}),
            12: ('MultiSurface', {'Polygon', 'CurvePolygon'}),
        }[kind]
        geometries = []
        for _ in range(integer()):
            item, offset = _wkb(data, offset)
            if allowed is not None and item['type'] not in allowed:
                raise ValueError('Unexpected geometry in GeoPackage ' + name)
            geometries.append(item)
        return {'type': name, 'geometries': geometries}, offset
    raise ValueError('Unsupported GeoPackage WKB geometry type %s' % kind)


def _geometry(blob):
    if len(blob) < 8 or blob[:2] != b'GP':
        raise ValueError('Invalid GeoPackage geometry header')
    flags = blob[3]
    if flags & 16:
        return None
    envelope = (flags >> 1) & 7
    if envelope > 4:
        raise ValueError('Invalid GeoPackage envelope')
    geometry, end = _wkb(blob, 8 + (0, 32, 48, 48, 64)[envelope])
    if end > len(blob):
        raise ValueError('Truncated GeoPackage geometry')
    return geometry


def _groups(db, layer, fields):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='layer_styles'").fetchone():
        return {}
    rows = db.execute('SELECT styleQML FROM layer_styles WHERE f_table_name=? ORDER BY useAsDefault DESC, id DESC', (layer,)).fetchall()
    if not rows or not rows[0][0]:
        return {}
    try:
        form = ET.fromstring(rows[0][0]).find('.//attributeEditorForm')
    except ET.ParseError as exc:
        raise ValueError('Cannot read QGIS attribute groups: ' + str(exc)) from exc
    groups = {}
    if form is not None:
        for group in form.iter('attributeEditorContainer'):
            name = group.get('name')
            if not name:
                continue
            names = [field.get('name') for field in group.iter('attributeEditorField')]
            unknown = [name for name in names if name not in fields]
            if unknown:
                raise ValueError('QGIS group %s refers to missing field(s): %s' % (name, ', '.join(unknown)))
            if names:
                groups.setdefault(name, []).extend(n for n in names if n not in groups.get(name, []))
    return groups


def _symbol_color(symbol, root, layer):
    """Read one supported QGIS symbol color as RGBA in the range 0–1."""
    layers = [item for item in symbol.findall('./layer') if item.get('enabled', '1') != '0']
    if len(layers) != 1 or layers[0].get('class') not in ('SimpleFill', 'SimpleLine', 'SimpleMarker'):
        raise ValueError('Only simple fill, line and marker symbols are supported')
    defined = layers[0].find('./data_defined_properties/Option/Option[@name="properties"]')
    if defined is not None and len(defined):
        raise ValueError('Data-defined symbol colors are not supported')
    key = 'line_color' if layers[0].get('class') == 'SimpleLine' else 'color'
    option = layers[0].find('./Option/Option[@name="%s"]' % key)
    if option is None:
        option = layers[0].find('./prop[@k="%s"]' % key)
    raw = option.get('value', option.get('v', '')) if option is not None else ''
    values = [int(value) for value in raw.split(',')[:4]]
    if len(values) != 4 or any(value < 0 or value > 255 for value in values):
        raise ValueError('Invalid QGIS symbol color')
    alpha = float(symbol.get('alpha', '1')) * float(root.findtext('./layerOpacity', '1'))
    if not 0 <= alpha <= 1:
        raise ValueError('Invalid QGIS symbol opacity')
    return tuple(value / 255 for value in values[:3]) + (values[3] / 255 * alpha,)


def layer_style(reference):
    """Return supported saved QGIS colors, keyed by their categorized value."""
    parts = split_layer(reference)
    if len(parts) != 2:
        raise ValueError('Choose a GeoPackage layer')
    path, layer = parts
    with closing(connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='layer_styles'").fetchone():
            raise ValueError('No saved QGIS style for layer ' + layer + '. Turn off Apply colors or choose Random by attribute.')
        rows = db.execute('SELECT styleQML FROM layer_styles WHERE f_table_name=? ORDER BY useAsDefault DESC, id DESC', (layer,)).fetchall()
    if not rows or not rows[0][0]:
        raise ValueError('No saved QGIS style for layer ' + layer + '. Turn off Apply colors or choose Random by attribute.')
    try:
        root = ET.fromstring(rows[0][0])
        renderer = root.find('./renderer-v2')
        if renderer is None:
            raise ValueError('QGIS style has no supported renderer')
        symbols = {symbol.get('name'): symbol for symbol in renderer.findall('./symbols/symbol')}
        if renderer.get('type') == 'singleSymbol':
            if len(symbols) != 1:
                raise ValueError('Expected one QGIS symbol')
            return {'field': None, 'colors': {None: _symbol_color(next(iter(symbols.values())), root, layer)}}
        if renderer.get('type') == 'categorizedSymbol':
            field = renderer.get('attr')
            categories = renderer.findall('./categories/category')
            if not field or not categories:
                raise ValueError('Invalid categorized QGIS style (expected a field and categories); single-symbol styles are also supported')
            colors = {}
            for category in categories:
                if category.get('render', 'true').lower() == 'false':
                    continue
                symbol = symbols.get(category.get('symbol'))
                value = category.get('value')
                if symbol is None or value is None:
                    raise ValueError('QGIS categorized style refers to a missing symbol or value')
                colors[str(value)] = _symbol_color(symbol, root, layer)
            if not colors:
                raise ValueError('QGIS categorized style has no enabled categories')
            return {'field': field, 'colors': colors}
        raise ValueError('Only single-symbol and categorized QGIS styles are supported')
    except (ET.ParseError, TypeError, ValueError) as exc:
        raise ValueError('Cannot use QGIS colors for %s: %s' % (layer, exc)) from exc


def layer_color(reference):
    """Return the saved uniform QGIS symbol color for backward compatibility."""
    style = layer_style(reference)
    if style['field'] is not None:
        raise ValueError('QGIS style uses categorized colors; use layer_style()')
    return style['colors'][None]


def layer_categories(reference):
    """Read categorized legend labels independently of symbol color support."""
    path, layer = split_layer(reference)
    with closing(connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='layer_styles'").fetchone():
            return None
        row = db.execute('SELECT styleQML FROM layer_styles WHERE f_table_name=? ORDER BY useAsDefault DESC, id DESC', (layer,)).fetchone()
    if not row or not row[0]:
        return None
    try:
        renderer = ET.fromstring(row[0]).find('./renderer-v2')
        if renderer is None or renderer.get('type') != 'categorizedSymbol':
            return None
        field = renderer.get('attr')
        categories = renderer.findall('./categories/category')
        if not field or not categories:
            return None
        return field, {category.get('value'): category.get('label') or category.get('value')
                       for category in categories if category.get('value') is not None}
    except ET.ParseError:
        return None


class GeoPackageReader(GeoJSONReader):
    def __init__(self, path, layer):
        with closing(connect(path)) as db:
            row = db.execute('SELECT column_name,srs_id FROM gpkg_geometry_columns WHERE table_name=?', (layer,)).fetchone()
            if row is None:
                raise ValueError('GeoPackage feature layer not found: ' + layer)
            geom_column, srs_id = row
            crs = db.execute('SELECT organization,organization_coordsys_id FROM gpkg_spatial_ref_sys WHERE srs_id=?', (srs_id,)).fetchone()
            if not crs or crs[0].upper() != 'EPSG' or crs[1] <= 0:
                raise ValueError('GeoPackage layer requires a named EPSG coordinate system')
            self.source_crs = 'EPSG:' + str(crs[1])
            quoted = '"' + layer.replace('"', '""') + '"'
            columns = db.execute('PRAGMA table_info(' + quoted + ')').fetchall()
            self.fields = [(col[1], 'N' if any(t in col[2].upper() for t in ('INT', 'REAL', 'FLOAT', 'DOUBLE', 'NUMERIC', 'DECIMAL', 'BOOL')) else 'C') for col in columns if col[1] != geom_column]
            self.groups = _groups(db, layer, [field[0] for field in self.fields])
            self.records = []
            self.shape_types = set()
            self.bbox = [float('inf'), float('inf'), -float('inf'), -float('inf')]
            cursor = db.execute('SELECT * FROM ' + quoted)
            names = [item[0] for item in cursor.description]
            for values in cursor:
                row = dict(zip(names, values))
                blob = row.pop(geom_column)
                if blob is None:
                    continue
                try:
                    geom = _geometry(blob)
                    if geom is None:
                        continue
                    shape = _shape(linearize_curves(geom))
                except (ValueError, KeyError, TypeError, IndexError, OverflowError, struct.error) as exc:
                    raise ValueError('GeoPackage layer %s: %s' % (layer, exc)) from exc
                self.records.append((shape, row))
                self.shape_types.update(shape.part_types or [shape.shapeType])
                for x, y in shape.points:
                    self.bbox = [min(self.bbox[0], x), min(self.bbox[1], y), max(self.bbox[2], x), max(self.bbox[3], y)]
        self.numRecords = len(self.records)
        if not self.records:
            raise NoGeometryError('GeoPackage layer has no geometry: ' + layer)


@lru_cache(maxsize=2)
def _cached(path, layer, mtime_ns, size):
    return GeoPackageReader(path, layer)


def geopackage_reader(reference):
    parts = split_layer(reference)
    if len(parts) != 2:
        raise ValueError('Choose a GeoPackage layer')
    stat = os.stat(parts[0])
    return _cached(parts[0], parts[1], stat.st_mtime_ns, stat.st_size)
