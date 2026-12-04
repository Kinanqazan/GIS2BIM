"""Read QGIS GeoJSON features for the shared Blender vector importer."""
from collections import namedtuple
from functools import lru_cache
import json
import math
import os
import re

Shape = namedtuple('Shape', 'shapeType points parts z polygon_groups part_types', defaults=[None, None])
Feature = namedtuple('Feature', 'shape record')


def is_geojson(path):
    return os.path.splitext(path)[1].lower() in ('.geojson', '.json')


def _source_crs(document):
    if 'crs' not in document:
        return 'EPSG:4326'
    definition = document['crs']
    if isinstance(definition, dict) and definition.get('type') == 'name':
        properties = definition.get('properties')
        name = properties.get('name') if isinstance(properties, dict) else None
        if isinstance(name, str):
            if name.upper() in ('OGC:CRS84', 'URN:OGC:DEF:CRS:OGC:1.3:CRS84'):
                return 'EPSG:4326'
            match = re.fullmatch(r'(?:EPSG:|urn:ogc:def:crs:EPSG:[^:]*:|https?://www.opengis.net/def/crs/EPSG/[^/]+/)([0-9]+)', name, re.I)
            if match:
                return 'EPSG:' + match[1]
    raise ValueError('Unknown GeoJSON CRS. Re-export from QGIS with a named EPSG CRS.')


def _shape(geometry):
    kind = geometry['type']
    if kind == 'GeometryCollection':
        shapes = [_shape(item) for item in geometry['geometries']]
        if not shapes:
            raise ValueError('Empty GeometryCollection')
        points, parts, heights, groups, part_types = [], [], [], [], []
        for shape in shapes:
            start_point, start_part = len(points), len(parts)
            points.extend(shape.points)
            heights.extend(shape.z)
            parts.extend(start_point + part for part in shape.parts)
            groups.extend([[start_part + index for index in group] for group in shape.polygon_groups or []])
            part_types.extend(shape.part_types or [shape.shapeType] * len(shape.parts))
        return Shape(shapes[0].shapeType, points, parts, heights, groups, part_types)
    if kind not in ('Point', 'MultiPoint', 'LineString', 'MultiLineString', 'Polygon', 'MultiPolygon'):
        raise ValueError('Unsupported vector geometry: ' + str(kind))
    coords = geometry['coordinates']
    polygon_groups = None
    if kind in ('Point', 'MultiPoint'):
        number = 1
        parts = [[coords] if kind == 'Point' else coords]
    elif kind in ('LineString', 'MultiLineString'):
        number = 3
        parts = [coords] if kind == 'LineString' else coords
    elif kind in ('Polygon', 'MultiPolygon'):
        number = 5
        polygons = [coords] if kind == 'Polygon' else coords
        parts = []
        polygon_groups = []
        for rings in polygons:
            if not rings:
                raise ValueError('Polygon contains no rings')
            polygon_groups.append(list(range(len(parts), len(parts) + len(rings))))
            parts.extend(rings)
    else:
        raise ValueError('Unsupported GeoJSON geometry: ' + str(kind))
    points, starts, heights = [], [], []
    has_z = False
    for part_index, part in enumerate(parts):
        if not isinstance(part, list) or len(part) < {1: 1, 3: 2, 5: 4}[number]:
            raise ValueError('Too few coordinates in ' + kind)
        for pos in part:
            if not isinstance(pos, list) or len(pos) not in (2, 3) or not all(
                    type(v) in (float, int) and math.isfinite(v) for v in pos):
                raise ValueError('Expected finite XY or XYZ positions')
        if number == 5:
            if part[0] != part[-1]:
                raise ValueError('Polygon ring is not closed')
            # The mesh builder expects clockwise exteriors and counterclockwise holes.
            is_hole = any(part_index in group[1:] for group in polygon_groups)
            clockwise = sum((b[0]-a[0]) * (b[1]+a[1]) for a, b in zip(part, part[1:])) >= 0
            if clockwise == is_hole:
                part = reversed(part)
        starts.append(len(points))
        for pos in part:
            points.append(tuple(pos[:2]))
            has_z |= len(pos) == 3
            heights.append(pos[2] if len(pos) == 3 else 0)
    if not points:
        raise ValueError('Empty ' + kind)
    return Shape(number + (10 if has_z else 0), points, starts, heights, polygon_groups)


class GeoJSONReader:
    def __init__(self, path):
        with open(path, encoding='utf-8-sig') as source:
            doc = json.load(source)
        if not isinstance(doc, dict):
            raise ValueError('Expected a GeoJSON object')
        self.source_crs = _source_crs(doc)
        kind = doc.get('type')
        if kind == 'FeatureCollection':
            features = doc.get('features')
        elif kind == 'Feature':
            features = [doc]
        else:
            features = [dict(type='Feature', geometry=doc)]
        if not isinstance(features, list):
            raise ValueError('Expected a GeoJSON features array')
        self.records = []
        numeric = {}
        self.shape_types = set()
        self.bbox = [math.inf, math.inf, -math.inf, -math.inf]
        for index, feature in enumerate(features, 1):
            try:
                if feature['type'] != 'Feature':
                    raise ValueError('Expected a Feature')
                geometry = feature['geometry']
                if geometry is None:
                    continue
                shape = _shape(geometry)
                props = feature.get('properties')
                props = {} if props is None else props
                if not isinstance(props, dict):
                    raise ValueError('Expected a properties object')
                for name, value in props.items():
                    numeric.setdefault(name, None)
                    if value is not None:
                        numeric[name] = numeric[name] is not False and isinstance(value, (int, float))
                    if isinstance(value, (dict, list)):
                        props[name] = json.dumps(value, ensure_ascii=False)
            except (TypeError, KeyError, ValueError, OverflowError) as exc:
                raise ValueError('GeoJSON feature %d: %s' % (index, exc)) from exc
            self.records.append((shape, props))
            self.shape_types.update(shape.part_types or [shape.shapeType])
            for x, y in shape.points:
                self.bbox = [min(self.bbox[0], x), min(self.bbox[1], y),
                             max(self.bbox[2], x), max(self.bbox[3], y)]
        if not self.records:
            raise ValueError('GeoJSON contains no geometry')
        self.fields = [(key, 'N' if flag else 'C') for key, flag in numeric.items()]
        self.numRecords = len(self.records)

    def iterShapeRecords(self):
        for shape, props in self.records:
            yield Feature(shape, [props.get(key) for key, _ in self.fields])

    def iterShapes(self):
        return (shape for shape, _ in self.records)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@lru_cache(maxsize=1)
def _cached_reader(path, mtime_ns, size):
    return GeoJSONReader(path)


def geojson_reader(path):
    stat = os.stat(path)
    return _cached_reader(path, stat.st_mtime_ns, stat.st_size)
