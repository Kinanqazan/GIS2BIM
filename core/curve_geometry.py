"""Convert GeoPackage circular arcs to display polylines without splitting features."""
import math


def _arc_points(start, middle, end):
    if any(len(point) > 2 and point[2] != start[2] for point in (middle, end)):
        raise ValueError('Non-planar circular arcs are not supported')
    ax, ay = start[:2]
    bx, by = middle[:2]
    cx, cy = end[:2]
    bx, by, cx, cy = bx-ax, by-ay, cx-ax, cy-ay
    b2, c2 = bx*bx + by*by, cx*cx + cy*cy
    if c2 == 0 and b2 > 0:
        ux, uy = ax + bx/2, ay + by/2
        radius = math.hypot(bx, by) / 2
        angle = math.atan2(ay-uy, ax-ux)
        points = []
        for index in range(361):
            if index == 0 or index == 360:
                points.append(list(start))
            elif index == 180:
                points.append(list(middle))
            else:
                position = [ux + radius*math.cos(angle + math.radians(index)),
                            uy + radius*math.sin(angle + math.radians(index))]
                if len(start) > 2:
                    position.append(start[2])
                points.append(position)
        return points
    determinant = 2 * (bx*cy - by*cx)
    if abs(determinant) <= 1e-14 * max(b2, c2):
        raise ValueError('Circular arc has collinear or repeated control points')
    ux = ax + (b2*cy - c2*by) / determinant
    uy = ay + (bx*c2 - cx*b2) / determinant
    angles = [math.atan2(p[1]-uy, p[0]-ux) for p in (start, middle, end)]
    radius = math.hypot(ax-ux, ay-uy)
    orientation = 1 if determinant > 0 else -1
    result = [list(start)]
    for index, (first, last) in enumerate(zip(angles, angles[1:])):
        sweep = (last-first) % (2*math.pi) if orientation > 0 else -((first-last) % (2*math.pi))
        count = max(1, math.ceil(abs(sweep) / math.radians(1)))
        for step in range(1, count):
            angle = first + sweep * step / count
            coords = [ux + radius*math.cos(angle), uy + radius*math.sin(angle)]
            if len(start) > 2:
                coords.append(start[2])
            result.append(coords)
        result.append(list((middle, end)[index]))
    return result


def curve_points(geometry):
    kind = geometry['type']
    if kind == 'LineString':
        return geometry['coordinates']
    if kind == 'CircularString':
        points = geometry['coordinates']
        if len(points) < 3 or len(points) % 2 == 0:
            raise ValueError('CircularString needs an odd number of at least three points')
        result = []
        for index in range(0, len(points)-2, 2):
            arc = _arc_points(*points[index:index+3])
            result.extend(arc if not result else arc[1:])
        return result
    if kind == 'CompoundCurve':
        result = []
        for child in geometry['geometries']:
            points = curve_points(child)
            if result and result[-1] != points[0]:
                raise ValueError('CompoundCurve segments are not connected')
            result.extend(points if not result else points[1:])
        return result
    raise ValueError('Unsupported curve type: ' + str(kind))


def linearize_curves(geometry):
    """Return equivalent line/polygon geometry with arcs sampled for display."""
    kind = geometry['type']
    if kind == 'GeometryCollection':
        return {'type': kind, 'geometries': [linearize_curves(item) for item in geometry['geometries']]}
    if kind in ('CircularString', 'CompoundCurve'):
        return {'type': 'LineString', 'coordinates': curve_points(geometry)}
    if kind == 'CurvePolygon':
        return {'type': 'Polygon', 'coordinates': [curve_points(ring) for ring in geometry['geometries']]}
    if kind == 'MultiCurve':
        return {'type': 'MultiLineString', 'coordinates': [curve_points(curve) for curve in geometry['geometries']]}
    if kind == 'MultiSurface':
        polygons = [linearize_curves(surface) for surface in geometry['geometries']]
        return {'type': 'MultiPolygon', 'coordinates': [polygon['coordinates'] for polygon in polygons]}
    return geometry
