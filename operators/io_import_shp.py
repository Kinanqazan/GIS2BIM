# -*- coding:utf-8 -*-
import os, sys, time
import json
import re
import random
import hashlib
import base64
import zlib
from functools import lru_cache
import bpy
from bpy.props import StringProperty, BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import Operator
import bmesh
import math
from mathutils import Vector
from mathutils.geometry import tessellate_polygon, delaunay_2d_cdt

import logging
log = logging.getLogger(__name__)

from ..core.lib.shapefile import Reader as shpReader

from ..core.geopackage import (NoGeometryError, geopackage_reader, is_geopackage,
	layer_bounds as geopackage_layer_bounds, layer_color as geopackage_layer_color,
	layer_style as geopackage_layer_style, layer_categories as geopackage_layer_categories,
	layer_metadata as geopackage_layer_metadata, layers as geopackage_layers, split_layer)
from ..core.geojson import GeoJSONReader, geojson_reader, is_geojson
from ..core.shapefile_encoding import shapefile_encoding
from ..geoscene import GeoScene, georefManagerLayout
from ..prefs import PredefCRS
from ..core import BBOX
from ..core import bonsai_pset_display
from ..core.proj import Reproj
from ..core.proj.shapefile_crs import CRSInspectionError, inspect_shapefile_crs, inspect_shapefile_set, suggest_wgs84_utm, transform_coordinates
from ..core.ifc_georeference import (GeoreferenceError, create_map_conversion, existing_map_origin,
	set_direct_site_placement, validate_new_direct_placement, validate_new_map_conversion)
from ..core.utils import perf_clock

from .utils import adjust3Dview, getBBOX, DropToGround


def _triangulate_polygon_rings(rings):
	"""Triangulate a polygon with holes and check that its area is preserved."""
	def area(ring):
		return abs(sum(a.x * b.y - b.x * a.y for a, b in zip(ring, ring[1:] + ring[:1]))) / 2

	def valid(points, triangles):
		expected = area(rings[0]) - sum(area(ring) for ring in rings[1:])
		actual = sum(area([points[index] for index in triangle]) for triangle in triangles)
		return bool(triangles) and expected > 0 and abs(actual - expected) <= max(1e-12, expected * 1e-5)

	points = [point for ring in rings for point in ring]
	triangles = tessellate_polygon(rings)
	if valid(points, triangles):
		return points, triangles

	# Blender's regular tessellator can miss large parts of complex polygons.
	# Constrain every boundary edge, then select triangles inside the exterior
	# and outside all interior rings.
	edges = []
	start = 0
	for ring in rings:
		edges.extend((start + index, start + (index + 1) % len(ring)) for index in range(len(ring)))
		start += len(ring)
	vertices, _, faces, origins, _, _ = delaunay_2d_cdt(
		[Vector((point.x, point.y)) for point in points], edges, [], 0, 1e-6)
	if any(not origin or any(abs(points[index].z - points[origin[0]].z) > 1e-6 for index in origin)
			for origin in origins):
		raise ValueError('Cannot preserve polygon elevations during triangulation')
	result_points = [Vector((vertex.x, vertex.y, points[origin[0]].z)) for vertex, origin in zip(vertices, origins)]

	def inside(point, ring):
		hit = False
		for a, b in zip(ring, ring[1:] + ring[:1]):
			if (a.y > point.y) != (b.y > point.y) and point.x < (b.x - a.x) * (point.y - a.y) / (b.y - a.y) + a.x:
				hit = not hit
		return hit

	triangles = []
	for face in faces:
		center = sum((result_points[index] for index in face), Vector()) / len(face)
		if inside(center, rings[0]) and not any(inside(center, ring) for ring in rings[1:]):
			triangles.append(face)
	if not valid(result_points, triangles):
		raise ValueError('Cannot preserve polygon holes: invalid or overlapping rings')
	return result_points, triangles

def _add_line_tube(bm, coordinates, diameter):
	"""Build a capped six-sided tube, sharing rings between segments."""
	points = []
	for coordinate in coordinates:
		point = Vector(coordinate)
		if not points or (point - points[-1]).length_squared > 1e-20:
			points.append(point)
	if len(points) < 2:
		return
	directions = [(b - a).normalized() for a, b in zip(points, points[1:])]
	tangents = [directions[0]]
	for previous, following in zip(directions, directions[1:]):
		tangent = previous + following
		tangents.append(tangent.normalized() if tangent.length_squared > 1e-12 else following)
	tangents.append(directions[-1])
	reference = Vector((0, 0, 1)) if abs(tangents[0].z) < 0.9 else Vector((0, 1, 0))
	normal = tangents[0].cross(reference).normalized()
	rings = []
	for index, (point, tangent) in enumerate(zip(points, tangents)):
		if index:
			normal = tangents[index - 1].rotation_difference(tangent) @ normal
			normal = (normal - tangent * normal.dot(tangent)).normalized()
		binormal = tangent.cross(normal).normalized()
		ring = [bm.verts.new(point + (normal * math.cos(i * math.pi / 3) +
			binormal * math.sin(i * math.pi / 3)) * (diameter / 2)) for i in range(6)]
		rings.append(ring)
		if index:
			previous = rings[index - 1]
			for i in range(6):
				next_i = (i + 1) % 6
				bm.faces.new((previous[i], previous[next_i], ring[next_i], ring[i]))
	bm.faces.new(tuple(reversed(rings[0])))
	bm.faces.new(tuple(rings[-1]))


def _get_bonsai_tool():
	"""Use Bonsai only after it has been initialized by Blender.

	Importing bonsai.tool directly before Bonsai starts can cause a circular
	import. Checking at use time also supports enabling Bonsai after this add-on.
	"""
	tool = sys.modules.get("bonsai.tool")
	return tool if tool is not None and hasattr(tool, "Ifc") else None


_ifc_class_items_cache = {}
_ifc_class_fallback = [
	(name, name, '', 0 if name == 'IfcGeographicElement' else zlib.crc32(name.encode()) & 0x7fffffff)
	for name in ('IfcGeographicElement', 'IfcBuildingElementProxy', 'IfcBeam', 'IfcBuilding', 'IfcBuildingStorey',
		'IfcColumn', 'IfcSite', 'IfcSlab', 'IfcSpace', 'IfcWall')]


def _ifc_class_items(self, context):
	"""List concrete IFC products from the active model's schema."""
	tool = _get_bonsai_tool()
	try:
		model = tool.Ifc.get() if tool else None
		schema_name = model.schema_identifier if model else 'IFC4'
	except Exception:
		schema_name = 'IFC4'
	if schema_name not in _ifc_class_items_cache:
		try:
			import ifcopenshell
			import ifcopenshell.util.schema
			schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema_name)
			product = schema.declaration_by_name('IfcProduct')
			names = {item.name() for item in ifcopenshell.util.schema.get_subtypes(product)
				if not item.is_abstract()}
		except (ImportError, RuntimeError, AttributeError, ValueError):
			# IFC creation needs Bonsai; keep a useful selection when it is unavailable.
			return _ifc_class_fallback
		names = sorted(names, key=lambda name: (name != 'IfcGeographicElement', name))
		# Blender stores enum values as integers; stable values survive schema changes.
		_ifc_class_items_cache[schema_name] = [
			(name, name, '', 0 if name == 'IfcGeographicElement' else zlib.crc32(name.encode()) & 0x7fffffff)
			for name in names]
	return _ifc_class_items_cache[schema_name]


def _prepare_ifc_geometry(context, model):
	"""Check Bonsai's kernel before it can partially modify the IFC model."""
	props = getattr(context.scene, "BIMProjectProperties", None)
	if props is None or not hasattr(props, "geometry_library"):
		return False
	import ifcopenshell.geom
	def check(library):
		return ifcopenshell.geom.iterator(
			ifcopenshell.geom.settings(), model, 1, geometry_library=library)
	library = props.geometry_library
	try:
		check(library)
		return False
	except RuntimeError as exc:
		if library == 'opencascade' or 'Invalid hybrid kernel' not in str(exc):
			raise
		log.warning("Bonsai's %s kernel is unavailable; checking OpenCASCADE", library)
		check('opencascade')
		props.geometry_library = 'opencascade'
		return True


def _prepare_pset_properties(properties):
	"""Convert shapefile field values to IFC-compatible property dict."""
	pset_props = {}
	for key, value in properties.items():
		if isinstance(value, bytes):
			# IFC properties cannot store arbitrary binary values; keep them reversible.
			value = 'base64:' + base64.b64encode(value).decode('ascii')
		elif value is not None and not isinstance(value, (str, int, float)):
			value = str(value)
		pset_props[key] = value
	return pset_props


def _create_pset_for_element(model, element, properties, pset_name="Pset_GIS_Attributes"):
	"""Create a property set containing shapefile attributes on the IFC element."""
	if not properties:
		return
	from ifcopenshell.api.pset import add_pset, edit_pset

	pset_name = pset_name if pset_name.strip() else "Pset_GIS_Attributes"
	try:
		pset_props = _prepare_pset_properties(properties)
		pset = add_pset(model, product=element, name=pset_name)
		edit_pset(model, pset=pset, properties=pset_props, should_purge=False)
		log.info(f"Created Pset '{pset_name}' with {len(pset_props)} properties on element {element.id()}")
	except Exception as e:
		log.error(f"Failed to create IFC Pset for element {element.id()}: {e}", exc_info=True)
		raise


def _generate_random_color(rng):
	"""Generate a random color with good visibility."""
	# Use saturated, bright colors for visibility.
	hue = rng.random()
	saturation = 0.6 + rng.random() * 0.4  # 0.6-1.0 for vibrant colors
	value = 0.7 + rng.random() * 0.3  # 0.7-1.0 for bright colors

	# Convert HSV to RGB
	import colorsys
	rgb = colorsys.hsv_to_rgb(hue, saturation, value)
	return (rgb[0], rgb[1], rgb[2], 1.0)  # RGBA


def _get_color_for_field_value(value, color_map):
	"""Get or generate a color for a specific field value."""
	if value in color_map:
		return color_map[value]
	else:
		seed = int.from_bytes(hashlib.sha256(value.encode("utf-8")).digest(), "big")
		color = _generate_random_color(random.Random(seed))
		color_map[value] = color
		return color


def _assign_ifc_surface_style(model, element, material, tool):
	"""Link a Bonsai style to the material and the element's body geometry."""
	import bonsai.core.style
	import ifcopenshell.api.style

	style = tool.Ifc.get_entity(material)
	if style is None:
		style = bonsai.core.style.add_style(tool.Ifc, tool.Style, material)
	representation = getattr(element, "Representation", None)
	bodies = [rep for rep in (representation.Representations if representation else ())
		if rep.RepresentationIdentifier == "Body"]
	if not bodies:
		raise RuntimeError("IFC element has no Body representation")
	for body in bodies:
		ifcopenshell.api.style.assign_representation_styles(model, shape_representation=body, styles=[style])


def assign_blender_material(obj, color, field, value):
	"""Create a material for a field value and return it for IFC styling."""
	mat = bpy.data.materials.new(name=f"{field}: {value}")
	mat.diffuse_color = color
	mat.use_nodes = True
	bsdf = mat.node_tree.nodes.get("Principled BSDF")
	bsdf.inputs["Base Color"].default_value = color
	bsdf.inputs["Alpha"].default_value = color[3]
	if obj.data.materials:
		obj.data.materials[0] = mat
	else:
		obj.data.materials.append(mat)
	return mat


def assign_ifc_class_to_object(obj, ifc_class, predefined_type="", user_defined_type="", properties=None, sync_placement=False, pset_name="Pset_GIS_Attributes", property_groups=None, include_geopackage_fid=False):
	"""Assign IFC class to a Blender object using Bonsai API if available, otherwise use custom properties.
	If properties dict is provided and Bonsai is active, creates an IFC Pset with the shapefile field values."""
	properties = properties or {}
	tool = _get_bonsai_tool()
	if tool is not None:
		# Save object name before any operations (Bonsai may rename the object)
		obj_name = obj.name
		try:
			# Check if there's an active IFC project
			model = tool.Ifc.get()
			if model is None:
				log.warning("No active IFC project in Bonsai, falling back to custom properties")
				obj["IfcClass"] = ifc_class
				if predefined_type:
					obj["IfcPredefinedType"] = predefined_type
				if user_defined_type:
					obj["IfcUserDefinedType"] = user_defined_type
				return True

			# Record existing IFC elements before assignment so we can identify
			# the newly created element afterwards
			existing_elements = set(model)

			# Evaluate the new object's placement before Bonsai reads its world matrix.
			bpy.context.view_layer.update()
			placement = obj.matrix_world.copy() if sync_placement else None
			# Use Bonsai's built-in assign_class operator to properly handle
			# object naming, navigation panel updates, and IFC geometry representation
			bpy.ops.bim.assign_class(
				obj=obj_name,
				ifc_class=ifc_class,
				predefined_type=predefined_type or "",
				userdefined_type=user_defined_type or ""
			)

			# Find the newly created IFC element by looking for elements
			# that were not in the model before assign_class was called
			new_element = None
			for element in model:
				if element not in existing_elements and element.is_a() == ifc_class:
					new_element = element
					break

			if new_element is None:
				# Fallback: search by linked object name if element identity check failed
				for element in model:
					if element.is_a() == ifc_class:
						linked_obj = tool.Ifc.get_object(element)
						if linked_obj and linked_obj.name == obj_name:
							new_element = element
							break

			if new_element is not None:
				if sync_placement:
					linked_obj = tool.Ifc.get_object(new_element)
					if linked_obj is None or not getattr(new_element, 'Representation', None):
						raise RuntimeError('Bonsai did not create IFC geometry for ' + obj_name)
					# Bonsai's tessellation assignment can leave the IFC placement at the origin.
					linked_obj.matrix_world = placement
					bpy.context.view_layer.update()
					if 'FINISHED' not in bpy.ops.bim.edit_object_placement(obj=linked_obj.name):
						raise RuntimeError('Bonsai did not write IFC placement for ' + obj_name)
				if property_groups is not None:
					grouped = {name for names in property_groups.values() for name in names}
					ungrouped = {name: value for name, value in properties.items()
						if name not in grouped and (include_geopackage_fid or name.lower() != 'fid')}
					for group_name, field_names in property_groups.items():
						values = {name: properties[name] for name in field_names if name in properties}
						if group_name == 'Pset_GIS_Attributes':
							values.update(ungrouped)
							ungrouped = {}
						_create_pset_for_element(model, new_element,
							values, group_name)
					_create_pset_for_element(model, new_element, ungrouped, 'Pset_GIS_Attributes')
				else:
					_create_pset_for_element(model, new_element, properties, pset_name)
			else:
				if sync_placement:
					raise RuntimeError('Bonsai did not create an IFC element for ' + obj_name)
				log.warning(f"Could not identify new IFC element for '{obj_name}' to create Pset")

			log.info(f"Assigned IFC class '{ifc_class}' to object '{obj_name}' using Bonsai API")
			return True
		except Exception as e:
			log.error(f"Failed to assign IFC class using Bonsai API: {e}", exc_info=True)
			# Try to find the object by original name in case it was renamed
			try:
				if obj_name in bpy.data.objects:
					obj = bpy.data.objects[obj_name]
					obj["IfcClass"] = ifc_class
					if predefined_type:
						obj["IfcPredefinedType"] = predefined_type
					if user_defined_type:
						obj["IfcUserDefinedType"] = user_defined_type
			except Exception as fallback_e:
				log.error(f"Could not set fallback IFC properties: {fallback_e}")
			return False
	else:
		# Bonsai not available, use custom properties
		obj["IfcClass"] = ifc_class
		if predefined_type:
			obj["IfcPredefinedType"] = predefined_type
		if user_defined_type:
			obj["IfcUserDefinedType"] = user_defined_type
		log.info(f"Assigned IFC class '{ifc_class}' to object '{obj.name}' using custom properties")
		return True

PKG, SUBPKG = __package__.rsplit('.', maxsplit=1)

# Temporary storage for batch import file paths
_batch_files = []


def _selected_layer_files(files, settings):
	if not settings:
		return list(files)
	available = set(files)
	return [item.filepath for item in sorted(settings, key=lambda item: getattr(item, 'stackOrder', 0))
		if item.enabled and item.filepath in available]


def _group_geopackage_objects(model, tool, reference, objects):
	"""Create a fresh IFC group for this import and its QGIS legend categories."""
	import ifcopenshell.api.group

	entities = [(obj, tool.Ifc.get_entity(obj)) for obj in objects]
	entities = [(obj, entity) for obj, entity in entities if entity is not None]
	if not entities:
		return
	layer_name = split_layer(reference)[1]
	layer_group = ifcopenshell.api.group.add_group(model, name=layer_name)
	categories = geopackage_layer_categories(reference)
	by_category = {}
	ungrouped = []
	for obj, entity in entities:
		if categories and categories[0] in obj:
			value = str(obj[categories[0]])
			if value in categories[1]:
				by_category.setdefault(value, []).append(entity)
				continue
		ungrouped.append(entity)
	children = []
	for value, products in by_category.items():
		category_group = ifcopenshell.api.group.add_group(model, name=categories[1][value])
		ifcopenshell.api.group.assign_group(model, products=products, group=category_group)
		children.append(category_group)
	if children or ungrouped:
		ifcopenshell.api.group.assign_group(model, products=children + ungrouped, group=layer_group)


def _geopackage_category_collection(layer, categories, category_collections, properties):
	"""Mirror populated QGIS legend categories in the Blender Outliner."""
	if not categories or categories[0] not in properties:
		return layer
	value = properties[categories[0]]
	if value is None or str(value) not in categories[1]:
		return layer
	key = str(value)
	if key not in category_collections:
		collection = bpy.data.collections.new(categories[1][key])
		collection['QGIS category'] = categories[1][key]
		collection['QGIS field'] = categories[0]
		collection['QGIS value'] = key
		layer.children.link(collection)
		category_collections[key] = collection
	return category_collections[key]


def _vector_reader(path):
	if is_geopackage(path):
		return geopackage_reader(path)
	return geojson_reader(path) if is_geojson(path) else shpReader(path, encoding=shapefile_encoding(path))


def _validate_shapefile_text(path):
	"""Fail on unreadable DBF text before creating any imported elements."""
	if is_geojson(path) or is_geopackage(path):
		return
	try:
		with _vector_reader(path) as reader:
			for _ in reader.iterRecords():
				pass
	except UnicodeDecodeError as exc:
		raise ValueError('Cannot read text in %s using %s. Check its .cpg encoding.'
			% (os.path.basename(path), exc.encoding)) from exc


def _validate_ifc_geometry(path, separate_objects=True):
	"""Do not silently discard dimensions in a mixed IFC representation."""
	if not (is_geojson(path) or is_geopackage(path)):
		return
	with _vector_reader(path) as reader:
		if not separate_objects and len({kind % 10 for kind in reader.shape_types}) > 1:
			raise ValueError('IFC import of mixed geometry requires Separate objects for ' + os.path.basename(split_layer(path)[0]))
		for shape, _ in reader.records:
			if shape.part_types and len({kind % 10 for kind in shape.part_types}) > 1:
				raise ValueError('A feature in %s combines points, lines or surfaces; IFC import of mixed geometry is not yet supported.'
					% os.path.basename(split_layer(path)[0]))


def _vector_fields(reader):
	# PyShp prepends the DBF deletion marker to its field descriptions.
	return reader.fields if isinstance(reader, GeoJSONReader) else reader.fields[1:]


def _shape_types(reader):
	return reader.shape_types if isinstance(reader, GeoJSONReader) else {reader.shapeType}


def _inspect_vector_crs(path):
	if not is_geojson(path) and not is_geopackage(path):
		return inspect_shapefile_crs(path)
	code = geopackage_layer_metadata(path)['source_crs'] if is_geopackage(path) else _vector_reader(path).source_crs
	return {'crs': {'type': 'NamedCRS', 'name': code}, 'candidates': [(code, 100)]}


def _crs_preview(filepaths, inspection=None):
	groups, errors = inspection if inspection is not None else inspect_shapefile_set(filepaths, _inspect_vector_crs)
	lines = []
	for group in groups:
		name = group['crs'].get('name', 'Unknown CRS')
		candidates = group['candidates']
		match = (' / '.join('%s (%d%%)' % item for item in candidates[:2])
			if candidates else 'no EPSG match')
		lines.append('%s: %s' % (name, match))
		lines.append('%d file(s)' % len(group['files']))
	for path, error in errors:
		log.warning('Cannot inspect CRS for %s: %s', path, error)
	if errors:
		lines.append('%d file(s): CRS unavailable; see logs' % len(errors))
	return json.dumps(lines)


def _draw_crs_preview(layout, preview, operator):
	if not preview:
		return
	box = layout.box()
	lines = json.loads(preview)
	matches = json.loads(operator.crsMatches or '[]')
	box.label(text='Coordinates')
	_draw_source_crs(box, matches, lines, operator)


def _draw_source_crs(box, matches, lines, operator):
	sources = list(dict.fromkeys(source for source, _ in matches))
	unavailable = any('CRS unavailable' in line for line in lines)
	uncertain = any(confidence < 100 for _, confidence in matches)
	if sources:
		box.label(text='Source: ' + ', '.join(sources))
	elif lines:
		box.label(text='Source CRS could not be identified.', icon='ERROR')
	if unavailable:
		box.label(text='Source CRS unavailable for some data; see logs.', icon='ERROR')
	if lines and (not matches or uncertain or unavailable or len(sources) > 1):
		box.prop(operator, 'showCRSDetails', text='Coordinate details',
			icon='TRIA_DOWN' if operator.showCRSDetails else 'TRIA_RIGHT', emboss=False)
		if operator.showCRSDetails:
			for line in lines:
				if not line.endswith(' file(s)'):
					box.label(text=line)


_DIRECT_PLACEMENT_KEY = 'bgis_direct_site_placement'
_PLACEMENT_MODES = (
	('MAP', 'IFC map conversion', 'Store the CRS and projected offset in the IFC map conversion'),
	('DIRECT', 'Direct Site placement', 'Write projected coordinates into Site placement for viewers that display local IFC coordinates'),
)


def _draw_geometry_options(operator, layout, vertical_gap=False, per_layer=False):
	box = layout.box()
	box.label(text='Geometry')
	box.prop(operator, 'vertsElevSource', text='Elevation')
	if operator.vertsElevSource == 'OBJ':
		box.prop(operator, 'objElevLst', text='Elevation object')
	elif operator.vertsElevSource == 'FIELD':
		box.prop(operator, 'fieldElevName', text='Elevation field')
	elif operator.vertsElevSource == 'MANUAL':
		box.prop(operator, 'manualElevation')

	if not per_layer:
		split = box.row(align=True).split(factor=0.16, align=True)
		split.label(text='Extrusion')
		if operator.extrusionChoice == '__NONE__':
			split.prop(operator, 'extrusionChoice', text='')
		else:
			extrusion = split.split(factor=0.32 if operator.extrusionChoice == '__MANUAL__' else 0.68, align=True)
			extrusion.prop(operator, 'extrusionChoice', text='')
			if operator.extrusionChoice == '__MANUAL__':
				axis = extrusion.split(factor=0.24, align=True)
				axis.prop(operator, 'extrusionAxis', text='')
				axis.prop(operator, 'manualExtrusion', text='Distance')
			else:
				extrusion.prop(operator, 'extrusionAxis', text='')
		points = box.row(align=True)
		points.prop(operator, 'pointMarkers', text='3D point markers')
		if operator.pointMarkers:
			points.prop(operator, 'pointMarkerDiameter', text='Diameter')
		lines = box.row(align=True)
		lines.prop(operator, 'lineTubes', text='3D lines')
		if operator.lineTubes:
			lines.prop(operator, 'lineDiameter', text='Diameter')
	if vertical_gap:
		gap = box.row(align=True)
		gap.prop(operator, 'useVerticalGap', text='Vertical gap')
		if operator.useVerticalGap:
			gap.prop(operator, 'gapMode', text='')
			gap.prop(operator, 'verticalGap', text='Gap')


def _extrusion_choices(operator, context):
	if hasattr(operator, 'filepath'):
		try:
			fields = _vector_fields(_vector_reader(operator.filepath))
			choices = [(field[0], field[0], '') for field in fields]
		except (ValueError, OSError):
			choices = []
	else:
		choices = _batch_field_choices(numeric=True)
	choices = [('__MANUAL__', 'Manual', 'Enter one extrusion distance')] + choices
	key = ('extrusion-menu', tuple(item[0] for item in choices))
	if key not in _batch_field_items:
		_batch_field_items[key] = [('__NONE__', 'None', 'Do not extrude')] + choices
	return _batch_field_items[key]


def _update_extrusion_choice(operator, context):
	operator.useFieldExtrude = operator.extrusionChoice != '__NONE__'
	if operator.useFieldExtrude:
		operator.fieldExtrudeName = operator.extrusionChoice


def _init_extrusion_choice(operator, context):
	options = {item[0] for item in _extrusion_choices(operator, context)}
	selected = operator.fieldExtrudeName if operator.useFieldExtrude else '__NONE__'
	operator.extrusionChoice = selected if selected in options else '__NONE__'


def _direct_project_state(scene, model):
	state = json.loads(scene.get(_DIRECT_PLACEMENT_KEY, '[]'))
	projects = model.by_type('IfcProject')
	return state if state and len(projects) == 1 and state[0] == projects[0].GlobalId else None


@lru_cache(maxsize=32)
def _wgs84_target_from_files(file_versions):
	bounds = []
	for path, _, _ in file_versions:
		if is_geopackage(path):
			bounds.append(geopackage_layer_bounds(path))
		else:
			with _vector_reader(path) as reader:
				bounds.append(tuple(reader.bbox))
	if not bounds or not all(bounds):
		return ''
	extent = (min(b[0] for b in bounds), min(b[1] for b in bounds),
		max(b[2] for b in bounds), max(b[3] for b in bounds))
	return suggest_wgs84_utm(extent) or ''


def _suggest_wgs84_target(files):
	try:
		versions = []
		for path in files:
			stat = os.stat(split_layer(path)[0] if is_geopackage(path) else path)
			versions.append((path, stat.st_mtime_ns, stat.st_size))
		return _wgs84_target_from_files(tuple(versions))
	except (ValueError, OSError, TypeError):
		return ''


def _suggested_ifc_crs(operator):
	settings = getattr(operator, 'layerSettings', None)
	matches = json.loads(getattr(operator, 'crsMatches', '') or '[]')
	if settings and matches and all(source == 'EPSG:4326' for source, _ in matches):
		return _suggest_wgs84_target(_selected_layer_files(_batch_files, settings))
	return operator.suggestedCRS


def _init_crs_dialog(operator, files, scene):
	groups, errors = inspect_shapefile_set(files, _inspect_vector_crs)
	operator.suggestedCRS = ''
	operator.projectCRS = ''
	operator.crsPreview = _crs_preview(files, (groups, errors))
	operator.crsMatches = json.dumps([group['candidates'][0] for group in groups
		if group['candidates']])
	tool = _get_bonsai_tool()
	model = tool.Ifc.get() if tool else None
	if model is not None and model.schema.upper() == 'IFC4':
		state = _direct_project_state(scene, model)
		if state:
			operator.placementMode = 'DIRECT'
			operator.projectCRS = state[1]
			operator.targetCRS = state[1]
			return
		operations = model.by_type('IfcCoordinateOperation')
		if len(operations) == 1:
			operator.placementMode = 'MAP'
			operator.projectCRS = operations[0].TargetCRS.Name or ''
			operator.targetCRS = operator.projectCRS
			return
	if groups and not errors and all(len(group['candidates']) == 1 for group in groups):
		candidates = {group['candidates'][0][0] for group in groups}
		if len(candidates) == 1:
			candidate = candidates.pop()
			if candidate == 'EPSG:4326':
				operator.suggestedCRS = _suggest_wgs84_target(files)
				operator.targetCRS = '' if getattr(operator, 'layerSettings', None) else operator.suggestedCRS
				return
			if any(group['crs']['type'] == 'NamedCRS' for group in groups):
				try:
					# Verify that a named source is a projected, metre-based IFC target.
					transform_coordinates(candidate, candidate)
				except (ValueError, OSError) as exc:
					log.info('Source CRS cannot be suggested as IFC target: %s', exc)
					return
			elif not all(group['crs']['type'] in ('ProjectedCRS', 'CompoundCRS') for group in groups):
				return
			operator.suggestedCRS = candidate
			operator.targetCRS = candidate


def _draw_ifc_crs(operator):
	box = operator.layout.box()
	box.label(text='Coordinates')
	matches = json.loads(operator.crsMatches or '[]')
	_draw_source_crs(box, matches, json.loads(operator.crsPreview or '[]'), operator)
	if operator.projectCRS:
		label = 'Direct Site placement' if operator.placementMode == 'DIRECT' else 'IFC map conversion'
		box.label(text='Project placement: ' + label)
	else:
		box.prop(operator, 'placementMode')
	if operator.placementMode == 'DIRECT':
		box.label(text='Writes Site coordinates without an IFC map conversion.', icon='INFO')
	uncertain = any(confidence < 100 for _, confidence in matches)
	suggestion = _suggested_ifc_crs(operator)
	if operator.projectCRS:
		box.label(text='Existing IFC CRS: ' + operator.projectCRS)
	elif suggestion:
		label = 'Suggested IFC target: ' if uncertain or any(source != suggestion for source, _ in matches) else 'Detected IFC target: '
		box.label(text=label + suggestion)
		box.prop(operator, 'overrideTarget')
		if operator.overrideTarget:
			box.prop(operator, 'targetCRS')
	else:
		box.label(text='Select layers in one area or enter the projected IFC target CRS.')
		box.prop(operator, 'targetCRS')
	if uncertain:
		box.label(text='Check the suggested source CRS in QGIS before confirming.', icon='INFO')
		box.prop(operator, 'confirmCRS')


def _selected_ifc_crs(operator):
	if operator.projectCRS:
		return operator.projectCRS.strip().upper()
	if not operator.overrideTarget:
		suggestion = _suggested_ifc_crs(operator)
		if suggestion:
			return suggestion
		if getattr(operator, 'layerSettings', None) and operator.suggestedCRS and operator.targetCRS == operator.suggestedCRS:
			return ''
	return operator.targetCRS.strip().upper()


def _ifc_crs_plan(operator, files, scene):
	from ifcopenshell.util.unit import calculate_unit_scale
	target = _selected_ifc_crs(operator)
	if not target and not operator.overrideTarget:
		# Recompute the detected target if the dialog state did not reach execute.
		# This also checks for an existing IFC CRS before considering the source.
		_init_crs_dialog(operator, files, scene)
		target = _selected_ifc_crs(operator)
		if not target:
			_, errors = inspect_shapefile_set(files, _inspect_vector_crs)
			if errors:
				raise CRSInspectionError(errors[0][1])
	if not target:
		raise CRSInspectionError('No single target CRS could be suggested. Select layers in one area or enter your project\'s projected EPSG code.')
	if not re.fullmatch(r'EPSG:[0-9]+', target):
		raise CRSInspectionError('Enter a projected target EPSG code, for example EPSG:25832')
	tool = _get_bonsai_tool()
	model = tool.Ifc.get() if tool else None
	if model is None:
		raise GeoreferenceError('Open or create an IFC4 project in Bonsai first')
	scale = calculate_unit_scale(model)
	_ifc_project_origin(scene, tool, model, target, scale, operator.placementMode)
	groups, errors = inspect_shapefile_set(files, _inspect_vector_crs)
	if errors or not groups:
		raise CRSInspectionError(errors[0][1] if errors else 'No shapefile CRS was found')
	sources = {}
	for group in groups:
		matches = group['candidates']
		if not matches or (len(matches) > 1 and matches[0][1] <= matches[1][1]):
			raise CRSInspectionError('Ambiguous source CRS. In QGIS, verify and re-export: ' + os.path.basename(group['files'][0]))
		source, confidence = matches[0]
		if confidence < 100 and not operator.confirmCRS:
			raise CRSInspectionError('Verify the suggested source CRS in QGIS before importing ' + os.path.basename(group['files'][0]))
		operation = transform_coordinates(source, target)
		log.info('%s to %s: %s (accuracy %s m)', source, target, operation['description'], operation['accuracy_metres'])
		for path in group['files']:
			with _vector_reader(path) as shp:
				if not _shape_types(shp) <= {1, 3, 5}:
					raise CRSInspectionError('Georeferenced import currently supports 2D points, lines and polygons: ' + os.path.basename(path))
			sources[path] = source
	return target, sources


class IMPORTGIS_OT_ifc_map_conversion(Operator):
	bl_idname = 'importgis.ifc_map_conversion'
	bl_label = 'Set IFC Project Placement'
	bl_options = {'INTERNAL', 'UNDO'}
	parameters: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	placementMode: EnumProperty(items=_PLACEMENT_MODES, default='MAP', options={'HIDDEN', 'SKIP_SAVE'})
	transaction_key = ''

	def execute(self, context):
		from bonsai.bim.ifc import IfcStore
		return IfcStore.execute_ifc_operator(self, context)

	def _execute(self, context):
		tool = _get_bonsai_tool()
		model = tool.Ifc.get()
		parameters = json.loads(self.parameters)
		if self.placementMode == 'MAP':
			create_map_conversion(model, *parameters)
		else:
			eastings, northings, target, scale = parameters
			set_direct_site_placement(model, *parameters)
			props = tool.Georeference.get_georeference_props()
			# Keep the Blender scene close to zero while Bonsai writes projected placements.
			props.blender_offset_x = str(eastings / scale)
			props.blender_offset_y = str(northings / scale)
			props.blender_offset_z = '0'
			props.blender_x_axis_abscissa = '1'
			props.blender_x_axis_ordinate = '0'
			props.has_blender_offset = True
			context.scene[_DIRECT_PLACEMENT_KEY] = json.dumps([
				model.by_type('IfcProject')[0].GlobalId, target, eastings, northings])
			for element in model.by_type('IfcSpatialStructureElement'):
				obj = tool.Ifc.get_object(element)
				if obj is not None:
					tool.Geometry.get_blender_offset_type(obj)
		return {'FINISHED'}


def _ifc_project_origin(scene, tool, model, target, scale, mode):
	if model.schema.upper() != 'IFC4':
		raise GeoreferenceError('Shapefile georeferencing requires an IFC4 project')
	props = tool.Georeference.get_georeference_props()
	state = _direct_project_state(scene, model)
	if state:
		if mode != 'DIRECT' or target != state[1]:
			raise GeoreferenceError('This IFC already uses Direct Site placement. Use a fresh project to change placement mode or CRS')
		from ifcopenshell.util.placement import get_local_placement
		sites = model.by_type('IfcSite')
		if (not props.has_blender_offset or model.by_type('IfcCoordinateOperation') or len(sites) != 1
			or not sites[0].ObjectPlacement or not sites[0].ObjectPlacement.is_a('IfcLocalPlacement')):
			raise GeoreferenceError('The IFC direct placement or its Blender offset has changed')
		placement = get_local_placement(sites[0].ObjectPlacement)
		origin = state[2], state[3]
		if (any(abs(actual * scale - expected) > 1e-6
				for actual, expected in zip(placement[:3, 3], (*origin, 0)))
			or any(abs(float(actual) * scale - expected) > 1e-6 for actual, expected in zip(
				(props.blender_offset_x, props.blender_offset_y, props.blender_offset_z), (*origin, 0)))
			or float(props.blender_x_axis_abscissa) != 1 or float(props.blender_x_axis_ordinate) != 0):
			raise GeoreferenceError('The IFC Site or Blender offset no longer matches the original direct placement')
		return origin
	if props.has_blender_offset:
		raise GeoreferenceError('This IFC has an existing Bonsai Blender offset. Start with a fresh IFC4 project')
	if mode == 'DIRECT':
		validate_new_direct_placement(model, 0, 0, target, scale)
		return None
	origin = existing_map_origin(model, target, scale)
	if origin is None:
		validate_new_map_conversion(model, 0, 0, target, scale)
	return origin


def _establish_ifc_origin(geoscn, target, bbox, mode):
	from ifcopenshell.util.unit import calculate_unit_scale
	tool = _get_bonsai_tool()
	model = tool.Ifc.get() if tool else None
	if model is None:
		raise GeoreferenceError('Open an IFC4 project in Bonsai first')
	if geoscn.scale != 1:
		raise GeoreferenceError('Use a scene without BlenderGIS map scaling')
	scale = calculate_unit_scale(model)
	origin = _ifc_project_origin(geoscn.scn, tool, model, target, scale, mode)
	if geoscn.hasOriginPrj:
		if geoscn.crs != target:
			raise GeoreferenceError('Scene already uses another CRS. Start in a fresh IFC4 scene')
		scene_origin = geoscn.getOriginPrj()
		if origin and any(abs(a - b) > 1e-6 for a, b in zip(origin, scene_origin)):
			raise GeoreferenceError('The scene origin differs from the IFC origin. Use a fresh scene')
	else:
		scene_origin = bbox.center
	if origin is None:
		origin = scene_origin
		result = bpy.ops.importgis.ifc_map_conversion(parameters=json.dumps([*origin, target, scale]), placementMode=mode)
		if 'FINISHED' not in result:
			raise GeoreferenceError('Could not set the IFC project placement')
	if geoscn.crs != target:
		geoscn.crs = target
	if not geoscn.hasOriginPrj:
		geoscn.setOriginPrj(*origin, synch=False)
	return origin

featureType={
0:'Null',
1:'Point',
3:'PolyLine',
5:'Polygon',
8:'MultiPoint',
11:'PointZ',
13:'PolyLineZ',
15:'PolygonZ',
18:'MultiPointZ',
21:'PointM',
23:'PolyLineM',
25:'PolygonM',
28:'MultiPointM',
31:'MultiPatch'
}


"""
dbf fields type:
	C is ASCII characters
	N is a double precision integer limited to around 18 characters in length
	D is for dates in the YYYYMMDD format, with no spaces or hyphens between the sections
	F is for floating point numbers with the same length limits as N
	L is for logical data which is stored in the shapefile's attribute table as a short integer as a 1 (true) or a 0 (false).
	The values it can receive are 1, 0, y, n, Y, N, T, F or the python builtins True and False
"""


class IMPORTGIS_OT_shapefile_file_dialog(Operator):
	"""Select shp file, loads the fields and start importgis.shapefile_props_dialog operator"""

	bl_idname = "importgis.shapefile_file_dialog"
	bl_description = 'Import ESRI shapefile (.shp)'
	bl_label = "Import Vector Layer"
	bl_options = {'INTERNAL'}

	# Import dialog properties
	filepath: StringProperty(
		name="File Path",
		description="Filepath used for importing the file",
		maxlen=1024,
		subtype='FILE_PATH' )

	filename_ext = ".shp"

	filter_glob: StringProperty(
			default = "*.shp;*.geojson;*.json",
			options = {'HIDDEN'} )

	def invoke(self, context, event):
		context.window_manager.fileselect_add(self)
		return {'RUNNING_MODAL'}

	def draw(self, context):
		layout = self.layout
		layout.label(text="Options will be available")
		layout.label(text="after selecting a file")

	def execute(self, context):
		if os.path.exists(self.filepath):
			bpy.ops.importgis.shapefile_props_dialog('INVOKE_DEFAULT', filepath=self.filepath)
		else:
			self.report({'ERROR'}, "Invalid filepath")
		return{'FINISHED'}



class IMPORTGIS_OT_shapefile_props_dialog(Operator):
	"""Shapefile importer properties dialog"""

	bl_idname = "importgis.shapefile_props_dialog"
	bl_description = 'Import ESRI shapefile (.shp)'
	bl_label = "Import Vector Layer"
	bl_options = {"INTERNAL"}

	filepath: StringProperty()
	crsPreview: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	crsMatches: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	projectCRS: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	suggestedCRS: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	georefIFC: BoolProperty(default=True, options={'HIDDEN'})
	placementMode: EnumProperty(name='IFC placement', items=_PLACEMENT_MODES, default='MAP', options={'SKIP_SAVE'})
	overrideTarget: BoolProperty(name='Choose a different target CRS', options={'SKIP_SAVE'})
	targetCRS: StringProperty(name='IFC target CRS', options={'SKIP_SAVE'})
	confirmCRS: BoolProperty(name='I verified the source CRS in QGIS', options={'SKIP_SAVE'})
	showCRSDetails: BoolProperty(name='Coordinate details', default=False, options={'SKIP_SAVE'})

	#special function to auto redraw an operator popup called through invoke_props_dialog
	def check(self, context):
		return True

	def listFields(self, context):
		fieldsItems = []
		try:
			shp = _vector_reader(self.filepath)
		except Exception as e:
			log.warning("Unable to read shapefile fields", exc_info=True)
			return fieldsItems
		fields = _vector_fields(shp)
		for i, field in enumerate(fields):
			#put each item in a tuple (key, label, tooltip)
			fieldsItems.append( (field[0], field[0], '') )
		return fieldsItems

	def listExtrusionChoices(self, context):
		fields = IMPORTGIS_OT_shapefile_props_dialog.listFields(self, context)
		key = ('single-extrusion', self.filepath, tuple(item[0] for item in fields))
		if key not in _batch_field_items:
			_batch_field_items[key] = [('__MANUAL__', 'Manual', 'Enter one extrusion distance')] + fields
		return _batch_field_items[key]

	# Shapefile CRS definition
	def listPredefCRS(self, context):
		return PredefCRS.getEnumItems()

	def listObjects(self, context):
		objs = []
		for index, object in enumerate(bpy.context.scene.objects):
			if object.type == 'MESH':
				#put each object in a tuple (key, label, tooltip) and add this to the objects list
				objs.append((object.name, object.name, "Object named " + object.name))
		return objs

	reprojection: BoolProperty(
			name="Specifiy shapefile CRS",
			description="Specifiy shapefile CRS if it's different from scene CRS",
			default=False )

	shpCRS: EnumProperty(
		name = "Shapefile CRS",
		description = "Choose a Coordinate Reference System",
		items = listPredefCRS)

	# Elevation source
	vertsElevSource: EnumProperty(
			name="Elevation source",
			description="Select the source of vertices z value",
			items=[
			('NONE', 'None', "Flat geometry"),
			('GEOM', 'Geometry', "Use z value from shape geometry if exists"),
			('FIELD', 'Field', "Extract z elevation value from an attribute field"),
			('OBJ', 'Object', "Get z elevation value from an existing ground mesh"),
			('MANUAL', 'Manual', "Enter one base elevation for all imported features"),
			],
			default='GEOM')
	manualElevation: FloatProperty(name='Base elevation', unit='LENGTH',
		description='Set the same base Z for all imported features, before any extrusion')
	pointMarkers: BoolProperty(name='Convert points to 3D markers', default=True, options={'SKIP_SAVE'},
		description='Represent each point as a solid sphere; point extrusion is ignored')
	pointMarkerDiameter: FloatProperty(name='Marker diameter', unit='LENGTH', default=1.0, min=0.000001,
		description='Diameter of the sphere centered on each source point')
	lineTubes: BoolProperty(name='3D lines', default=True, options={'SKIP_SAVE'},
		description='Show lines as six-sided tubes; line extrusion takes precedence')
	lineDiameter: FloatProperty(name='Line diameter', unit='LENGTH', default=0.1, min=0.000001,
		description='Diameter of the tube centered on each source line')

	# Elevation object
	objElevLst: EnumProperty(
		name="Elev. object",
		description="Choose the mesh from which extract z elevation",
		items=listObjects )

	# Elevation field
	'''
	useFieldElev: BoolProperty(
			name="Elevation from field",
			description="Extract z elevation value from an attribute field",
			default=True )
	'''
	fieldElevName: EnumProperty(
		name = "Elev. field",
		description = "Choose field",
		items = listFields )

	#Extrusion field
	useFieldExtrude: BoolProperty(
			name="Extrusion",
			description="Extrude using a manual distance or an attribute field",
			default=False )

	fieldExtrudeName: EnumProperty(
		name = "Source",
		description = "Choose a manual distance or a field",
		items = listExtrusionChoices )
	extrusionChoice: EnumProperty(name='Extrusion', items=_extrusion_choices,
		update=_update_extrusion_choice, options={'SKIP_SAVE'})
	manualExtrusion: FloatProperty(name='Extrusion distance', description='Extrusion distance for all features', unit='LENGTH', min=0, default=0)

	#Extrusion axis
	extrusionAxis: EnumProperty(
			name="Extrude along",
			description="Select extrusion axis",
			items=[ ('Z', 'z axis', "Extrude along Z axis"),
			('NORMAL', 'Normal', "Extrude along normal")] )

	#Create separate objects
	separateObjects: BoolProperty(
			name="Separate objects",
			description="Warning : can be very slow with lot of features",
			default=False )

	#Name objects from field
	useFieldName: BoolProperty(
			name="Object name from field",
			description="Extract name for created objects from an attribute field",
			default=False )
	fieldObjName: EnumProperty(
		name = "Field",
		description = "Choose field",
		items = listFields )

	# IFC Assignment
	assignIFC: BoolProperty(
			name="Create IFC elements",
			description="Assign IFC class to imported objects for Bonsai/BlenderBIM",
			default=True )
	
	ifcClass: EnumProperty(
			name="IFC Class",
			description="Choose an IFC class from the active project's schema",
			items=_ifc_class_items )
	
	ifcPredefinedType: StringProperty(
			name="IFC Predefined Type",
			description="IFC predefined type (optional)",
			default="" )
	
	ifcUserDefinedType: StringProperty(
			name="IFC User Defined Type",
			description="IFC user defined type (optional)",
			default="" )

	psetName: StringProperty(
			name="Property set name",
			description="IFC property set for shapefile attributes (blank uses the default)",
			default="Pset_GIS_Attributes" )

	# Random coloring
	useRandomColor: BoolProperty(
			name="Random color by field",
			description="Assign random colors (IfcSurfaceStyles) to objects based on unique field values",
			default=False )

	fieldColorName: EnumProperty(
		name = "Color field",
		description = "Choose field to base random coloring on",
		items = listFields )


	def draw(self, context):
		#Function used by blender to draw the panel.
		scn = context.scene
		layout = self.layout

		_draw_geometry_options(self, layout)

		objects = layout.box()
		objects.label(text='Objects and appearance')
		objects.prop(self, 'separateObjects')
		if self.separateObjects:
			row = objects.row(align=True)
			row.prop(self, 'useFieldName')
			if self.useFieldName:
				row.prop(self, 'fieldObjName', text='')
			row = objects.row(align=True)
			row.prop(self, 'useRandomColor')
			if self.useRandomColor:
				row.prop(self, 'fieldColorName', text='')

		ifc = layout.box()
		ifc.prop(self, 'assignIFC')
		if self.assignIFC:
			ifc.prop(self, 'ifcClass')
			if self.separateObjects:
				ifc.prop(self, 'psetName')

		geoscn = GeoScene()
		if self.assignIFC and self.georefIFC:
			_draw_ifc_crs(self)
			return
		_draw_crs_preview(layout, self.crsPreview, self)
		if is_geojson(self.filepath):
			georefManagerLayout(self, context)
			return
		#geoscnPrefs = context.preferences.addons['geoscene'].preferences
		if geoscn.isPartiallyGeoref:
			layout.prop(self, 'reprojection')
			if self.reprojection:
				self.shpCRSInputLayout(context)
			#
		else:
			self.shpCRSInputLayout(context)
		georefManagerLayout(self, context)


	def shpCRSInputLayout(self, context):
		layout = self.layout
		row = layout.row(align=True)
		#row.prop(self, "shpCRS", text='CRS')
		split = row.split(factor=0.35, align=True)
		split.label(text='CRS:')
		split.prop(self, "shpCRS", text='')
		row.operator("bgis.add_predef_crs", text='', icon='ADD')


	def invoke(self, context, event):
		_init_extrusion_choice(self, context)
		_init_crs_dialog(self, [self.filepath], context.scene)
		return context.window_manager.invoke_props_dialog(self, width=620)

	def execute(self, context):

		#elevField = self.fieldElevName if self.useFieldElev else ""
		elevField = self.fieldElevName if self.vertsElevSource == 'FIELD' else ""
		extrudField = self.fieldExtrudeName if self.useFieldExtrude and self.fieldExtrudeName != '__MANUAL__' else ""
		nameField = self.fieldObjName if self.useFieldName else ""
		if self.vertsElevSource == 'OBJ':
			if not self.objElevLst:
				self.report({'ERROR'}, "No elevation object")
				return {'CANCELLED'}
			else:
				objElevName = self.objElevLst
		else:
			objElevName = '' #will not be used

		geoscn = GeoScene()
		if geoscn.isBroken:
			self.report({'ERROR'}, "Scene georef is broken, please fix it beforehand")
			return {'CANCELLED'}

		if geoscn.hasCRS:
			if self.reprojection:
				shpCRS = self.shpCRS
			else:
				shpCRS = geoscn.crs
		else:
			shpCRS = self.shpCRS
		target = ''
		if self.assignIFC and self.georefIFC:
			try:
				target, sources = _ifc_crs_plan(self, [self.filepath], context.scene)
				shpCRS = sources[self.filepath]
			except (ValueError, OSError) as exc:
				self.report({'ERROR'}, str(exc))
				return {'CANCELLED'}

		# Prepare IFC parameters
		ifcClass = self.ifcClass if self.assignIFC else ""
		ifcPredefinedType = ""
		ifcUserDefinedType = ""

		# Prepare coloring parameters
		colorField = self.fieldColorName if self.separateObjects and self.useRandomColor else ""

		log.info(f"IFC Assignment: assignIFC={self.assignIFC}, ifcClass={ifcClass}")
		log.info(f"Random coloring: useRandomColor={self.useRandomColor}, colorField={colorField}")

		try:
			result = bpy.ops.importgis.shapefile('INVOKE_DEFAULT', filepath=self.filepath, shpCRS=shpCRS,
				targetCRS=target, placementMode=self.placementMode, elevSource=self.vertsElevSource,
				manualElevation=self.manualElevation,
				pointMarkers=self.pointMarkers, pointMarkerDiameter=self.pointMarkerDiameter,
				lineTubes=self.lineTubes, lineDiameter=self.lineDiameter, manualExtrusion=self.manualExtrusion if self.useFieldExtrude and self.fieldExtrudeName == '__MANUAL__' else 0,
				fieldElevName=elevField, objElevName=objElevName, fieldExtrudeName=extrudField, fieldObjName=nameField,
				extrusionAxis=self.extrusionAxis, separateObjects=self.separateObjects,
				ifcClass=ifcClass, ifcPredefinedType=ifcPredefinedType, ifcUserDefinedType=ifcUserDefinedType, psetName=self.psetName,
				useRandomColor=self.separateObjects and self.useRandomColor, fieldColorName=colorField)
		except Exception as e:
			log.error('Shapefile import fails', exc_info=True)
			self.report({'ERROR'}, 'Shapefile import fails, check logs.')
			return {'CANCELLED'}
		if 'CANCELLED' in result:
			return {'CANCELLED'}

		return{'FINISHED'}


class IMPORTGIS_OT_shapefile(Operator):
	"""Import from ESRI shapefile file format (.shp)"""

	bl_idname = "importgis.shapefile" # important since its how bpy.ops.import.shapefile is constructed (allows calling operator from python console or another script)
	#bl_idname rules: must contain one '.' (dot) charactere, no capital letters, no reserved words (like 'import')
	bl_description = 'Import ESRI shapefile (.shp)'
	bl_label = "Import Vector Layer"
	bl_options = {"UNDO"}

	filepath: StringProperty()

	shpCRS: StringProperty(name = "Shapefile CRS", description = "Coordinate Reference System")
	targetCRS: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	placementMode: EnumProperty(items=_PLACEMENT_MODES, default='MAP', options={'HIDDEN', 'SKIP_SAVE'})

	elevSource: StringProperty(name = "Elevation source", description = "Elevation source", default='GEOM')
	manualElevation: FloatProperty(name='Base elevation', unit='LENGTH')
	pointMarkers: BoolProperty(name='Convert points to 3D markers', default=False)
	pointMarkerDiameter: FloatProperty(name='Marker diameter', unit='LENGTH', default=1.0, min=0.000001)
	lineTubes: BoolProperty(name='3D lines', default=False)
	lineDiameter: FloatProperty(name='Line diameter', unit='LENGTH', default=0.1, min=0.000001)
	manualExtrusion: FloatProperty(name='Extrusion distance', unit='LENGTH', min=0, default=0)
	verticalGap: FloatProperty(name='Vertical gap', unit='LENGTH', min=0, default=0)
	featureStart: IntProperty(default=0, min=0, options={'HIDDEN', 'SKIP_SAVE'})
	layerElevation: FloatProperty(default=0, options={'HIDDEN', 'SKIP_SAVE'})
	objElevName: StringProperty(name = "Elevation object name", description = "")

	fieldElevName: StringProperty(name = "Elevation field", description = "Field name")
	fieldExtrudeName: StringProperty(name = "Extrusion field", description = "Field name")
	fieldObjName: StringProperty(name = "Objects names field", description = "Field name")

	# IFC Assignment
	ifcClass: StringProperty(name = "IFC Class", description = "IFC class name for Bonsai/BlenderBIM", default="")
	ifcPredefinedType: StringProperty(name = "IFC Predefined Type", description = "IFC predefined type", default="")
	ifcUserDefinedType: StringProperty(name = "IFC User Defined Type", description = "IFC user defined type", default="")
	psetName: StringProperty(name="Property set name", default="Pset_GIS_Attributes")

	# Random coloring
	useRandomColor: BoolProperty(name = "Random color by field", description = "Assign random colors based on field values", default=False)
	fieldColorName: StringProperty(name = "Color field", description = "Field name for random coloring", default="")
	useQGISColor: BoolProperty(name="Use QGIS layer color", default=False, options={'HIDDEN'})
	includeGeoPackageFid: BoolProperty(name='Include GeoPackage fid', default=False, options={'HIDDEN'})

	#Extrusion axis
	extrusionAxis: EnumProperty(
			name="Extrude along",
			description="Select extrusion axis",
			items=[ ('Z', 'z axis', "Extrude along Z axis"),
			('NORMAL', 'Normal', "Extrude along normal")]
			)
	#Create separate objects
	separateObjects: BoolProperty(
			name="Separate objects",
			description="Import to separate objects instead one large object",
			default=False
			)

	@classmethod
	def poll(cls, context):
		return context.mode == 'OBJECT'

	def __del__(self):
		bpy.context.window.cursor_set('DEFAULT')

	def execute(self, context):

		try:
			_validate_shapefile_text(self.filepath)
			if self.ifcClass:
				_validate_ifc_geometry(self.filepath, self.separateObjects)
		except (ValueError, OSError) as exc:
			self.report({'ERROR'}, str(exc))
			return {'CANCELLED'}

		prefs = bpy.context.preferences.addons[PKG].preferences
		ifc_failures = 0
		if self.ifcClass:
			tool = _get_bonsai_tool()
			model = tool.Ifc.get() if tool is not None else None
			if model is None:
				self.report({'WARNING'}, "No active Bonsai IFC project: only custom properties will be saved")
			else:
				try:
					if _prepare_ifc_geometry(context, model):
						self.report({'WARNING'}, "Bonsai geometry kernel unavailable; switched to OpenCASCADE")
				except Exception:
					log.error("Bonsai geometry kernel is unavailable", exc_info=True)
					self.report({'ERROR'}, "Bonsai geometry kernel unavailable; check Bonsai installation and geometry settings")
					return {'CANCELLED'}

		log.info(f"IFC parameters received: ifcClass={self.ifcClass}, ifcPredefinedType={self.ifcPredefinedType}, ifcUserDefinedType={self.ifcUserDefinedType}")

		#Set cursor representation to 'loading' icon
		w = context.window
		w.cursor_set('WAIT')
		t0 = perf_clock()

		bpy.ops.object.select_all(action='DESELECT')

		#Path
		shpName = (split_layer(self.filepath)[1] if is_geopackage(self.filepath) else os.path.splitext(os.path.basename(self.filepath))[0])

		#Get shp reader
		log.info('Reading vector layer %s', self.filepath)
		try:
			shp = _vector_reader(self.filepath)
		except NoGeometryError as e:
			log.info('%s; skipping layer', e)
			if w:
				w.cursor_set('DEFAULT')
			self.report({'WARNING'}, str(e) + '; ignored')
			return {'FINISHED'}
		except Exception as e:
			log.error('Unable to read vector layer', exc_info=True)
			self.report({'ERROR'}, str(e))
			return {'CANCELLED'}

		#Check shape type
		if not _shape_types(shp) <= {1, 3, 5, 11, 13, 15}:
			self.report({'ERROR'}, "Cannot process multipoint, multipointZ, pointM, polylineM, polygonM and multipatch feature type")
			return {'CANCELLED'}

		if self.elevSource != 'FIELD':
			self.fieldElevName = ''

		if self.elevSource == 'OBJ':
			scn = bpy.context.scene
			elevObj = scn.objects[self.objElevName]
			rayCaster = DropToGround(scn, elevObj)

		#Get fields
		fields = _vector_fields(shp)
		fieldsNames = [field[0] for field in fields]
		log.debug('Attribute fields: %s', fieldsNames)

		if self.useRandomColor and (not self.separateObjects or not self.fieldColorName):
			self.report({'ERROR'}, "Random color requires separate objects and a color field")
			return {'CANCELLED'}
		qgis_style = None
		qgis_color_field_idx = None
		if self.useQGISColor:
			if not self.separateObjects or not is_geopackage(self.filepath) or self.useRandomColor:
				self.report({'ERROR'}, 'QGIS colors require separate objects and a GeoPackage layer')
				return {'CANCELLED'}
			try:
				qgis_style = geopackage_layer_style(self.filepath)
				if qgis_style['field'] is not None:
					try:
						qgis_color_field_idx = fieldsNames.index(qgis_style['field'])
					except ValueError as exc:
						raise ValueError('QGIS categorized color field not found: ' + qgis_style['field']) from exc
			except (ValueError, OSError) as exc:
				self.report({'ERROR'}, str(exc))
				return {'CANCELLED'}

		if self.separateObjects or self.fieldElevName or self.fieldObjName or self.fieldExtrudeName or (self.useRandomColor and self.fieldColorName):
			self.useDbf = True
		else:
			self.useDbf = False

		if self.fieldObjName and self.separateObjects:
			try:
				nameFieldIdx = fieldsNames.index(self.fieldObjName)
			except Exception as e:
				log.error('Unable to find name field', exc_info=True)
				self.report({'ERROR'}, "Unable to find name field")
				return {'CANCELLED'}

		if self.fieldElevName:
			try:
				zFieldIdx = fieldsNames.index(self.fieldElevName)
			except Exception as e:
				log.error('Unable to find elevation field', exc_info=True)
				self.report({'ERROR'}, "Unable to find elevation field")
				return {'CANCELLED'}

			if fields[zFieldIdx][1] not in ['N', 'F', 'L'] :
				self.report({'ERROR'}, "Elevation field do not contains numeric values")
				return {'CANCELLED'}

		if self.fieldExtrudeName:
			try:
				extrudeFieldIdx = fieldsNames.index(self.fieldExtrudeName)
			except ValueError:
				log.error('Unable to find extrusion field', exc_info=True)
				self.report({'ERROR'}, "Unable to find extrusion field")
				return {'CANCELLED'}

			if fields[extrudeFieldIdx][1] not in ['N', 'F', 'L'] :
				self.report({'ERROR'}, "Extrusion field do not contains numeric values")
				return {'CANCELLED'}

		# Color field lookup
		colorFieldIdx = None
		colorMap = {}
		colorMaterials = {}
		if self.useRandomColor and self.fieldColorName:
			try:
				colorFieldIdx = fieldsNames.index(self.fieldColorName)
				log.info(f"Color field '{self.fieldColorName}' found at index {colorFieldIdx}")
			except ValueError:
				log.error('Unable to find color field', exc_info=True)
				self.report({'ERROR'}, "Unable to find color field")
				return {'CANCELLED'}

		#Get shp and scene georef infos
		shpCRS = shp.source_crs if isinstance(shp, GeoJSONReader) else self.shpCRS
		geoscn = GeoScene()
		if geoscn.isBroken:
			self.report({'ERROR'}, "Scene georef is broken, please fix it beforehand")
			return {'CANCELLED'}

		scale = geoscn.scale #TODO

		projected_points = None
		if self.targetCRS:
			try:
				if not _shape_types(shp) <= {1, 3, 5}:
					raise GeoreferenceError('Georeferenced import currently supports 2D points, lines and polygons')
				bbox = BBOX(shp.bbox)
				if shpCRS != self.targetCRS:
					points = list(dict.fromkeys(tuple(pt[:2]) for shape in shp.iterShapes() for pt in shape.points))
					if not points:
						raise GeoreferenceError('Shapefile has no coordinates')
					transformed = transform_coordinates(shpCRS, self.targetCRS, points)['points']
					projected_points = dict(zip(points, transformed))
					x, y = zip(*transformed)
					bbox = BBOX(min(x), min(y), max(x), max(y))
				dx, dy = _establish_ifc_origin(geoscn, self.targetCRS, bbox, self.placementMode)
			except (ValueError, OSError, RuntimeError) as exc:
				self.report({'ERROR'}, str(exc))
				return {'CANCELLED'}

		if not self.targetCRS and not geoscn.hasCRS:
			try:
				geoscn.crs = shpCRS
			except Exception as e:
				log.error("Cannot set scene crs", exc_info=True)
				self.report({'ERROR'}, "Cannot set scene crs, check logs for more infos")
				return {'CANCELLED'}

		#Init reprojector class
		if not self.targetCRS and geoscn.crs != shpCRS:
			log.info("Data will be reprojected from {} to {}".format(shpCRS, geoscn.crs))
			try:
				rprj = Reproj(shpCRS, geoscn.crs)
			except Exception as e:
				log.error('Reprojection fails', exc_info=True)
				self.report({'ERROR'}, "Unable to reproject data, check logs for more infos.")
				return {'CANCELLED'}
			if rprj.iproj == 'EPSGIO':
				if shp.numRecords > 100:
					self.report({'ERROR'}, "Reprojection through online epsg.io engine is limited to 100 features. \nPlease install GDAL or pyproj module.")
					return {'CANCELLED'}

		#Get bbox
		if not self.targetCRS:
			bbox = BBOX(shp.bbox)
			if geoscn.crs != shpCRS:
				bbox = rprj.bbox(bbox)
			if not geoscn.isGeoref:
				dx, dy = bbox.center
				geoscn.setOriginPrj(dx, dy)
			else:
				dx, dy = geoscn.getOriginPrj()

		#Get reader iterator (using iterator avoids loading all data in memory)
		#warn, shp with zero field will return an empty shapeRecords() iterator
		#to prevent this issue, iter only on shapes if there is no field required
		if self.useDbf:
			#Note: using shapeRecord solve the issue where number of shapes does not match number of table records
			#because it iter only on features with geom and record
			shpIter = shp.iterShapeRecords()
		else:
			shpIter = shp.iterShapes()
		nbFeats = shp.numRecords

		#Create an empty BMesh
		bm = bmesh.new()
		#Extrusion is exponentially slow with large bmesh
		#it's fastest to extrude a small bmesh and then join it to a final large bmesh
		if not self.separateObjects and (self.fieldExtrudeName or self.manualExtrusion > 0):
			finalBm = bmesh.new()

		progress = -1

		if self.separateObjects:
			layer = bpy.data.collections.new(shpName)
			context.scene.collection.children.link(layer)
			categories = geopackage_layer_categories(self.filepath) if is_geopackage(self.filepath) else None
			category_collections = {}

		#Main iteration over features
		for i, feat in enumerate(shpIter):

			if self.useDbf:
				shape = feat.shape
				record = feat.record
			else:
				shape = feat

			if not shape.points:
				continue
			shpType = featureType[shape.shapeType]

			#Progress infos
			pourcent = round(((i+1)*100)/nbFeats)
			if pourcent in list(range(0, 110, 10)) and pourcent != progress:
				progress = pourcent
				if pourcent == 100:
					print(str(pourcent)+'%')
				else:
					print(str(pourcent), end="%, ")
				sys.stdout.flush() #we need to flush or it won't print anything until after the loop has finished

			#Deal with multipart features
			#If the shape record has multiple parts, the 'parts' attribute will contains the index of
			#the first point of each part. If there is only one part then a list containing 0 is returned
			if getattr(shape, 'part_types', None):
				partsIdx = shape.parts
			elif (shpType == 'PointZ' or shpType == 'Point'): #point layer has no attribute 'parts'
				partsIdx = [0]
			else:
				try: #prevent "_shape object has no attribute parts" error
					partsIdx = shape.parts
				except Exception as e:
					log.warning('Cannot access "parts" attribute for feature {} : {}'.format(i, e))
					partsIdx = [0]
			nbParts = len(partsIdx)

			#Get list of shape's points
			pts = shape.points
			nbPts = len(pts)

			#Skip null geom
			if nbPts == 0:
				continue #go to next iteration of the loop

			#Reproj geom
			if projected_points is not None:
				pts = [projected_points[tuple(pt[:2])] for pt in pts]
			elif not self.targetCRS and geoscn.crs != shpCRS:
				pts = rprj.pts(pts)

			#Get extrusion offset
			offset = self.manualExtrusion
			if self.fieldExtrudeName:
				try:
					offset = float(record[extrudeFieldIdx])
				except Exception as e:
					log.warning('Cannot extract extrusion value for feature {} : {}'.format(i, e))
					offset = 0 #null values will be set to zero

			#Iter over parts
			for j in range(nbParts):
				partType = featureType[shape.part_types[j]] if getattr(shape, 'part_types', None) else shpType
				polygon_groups = getattr(shape, 'polygon_groups', None) or []
				hole_group = next((group for group in polygon_groups if len(group) > 1 and j in group), None)
				if hole_group:
					if j != hole_group[0]:
						continue
					rings = []
					for part_index in hole_group:
						start = partsIdx[part_index]
						end = partsIdx[part_index + 1] if part_index + 1 < nbParts else nbPts
						ring = []
						for k, pt in enumerate(pts[start:end-1]):
							if self.elevSource == 'OBJ':
								z = rayCaster.rayCast(x=pt[0]-dx, y=pt[1]-dy).loc.z
							elif self.elevSource == 'FIELD':
								try:
									z = float(record[zFieldIdx])
								except (ValueError, TypeError):
									z = 0
							elif self.elevSource == 'MANUAL':
								z = self.manualElevation
							elif partType[-1] == 'Z' and self.elevSource == 'GEOM':
								z = shape.z[start+k]
							else:
								z = 0
							ring.append(Vector((pt[0]-dx, pt[1]-dy, z + self.layerElevation + (self.featureStart+i)*self.verticalGap)))
						rings.append(ring)
					try:
						points, triangles = _triangulate_polygon_rings(rings)
					except ValueError as exc:
						raise ValueError('%s, feature %s: %s' % (shpName, i + 1, exc)) from exc
					verts = [bm.verts.new(point) for point in points]
					faces = []
					for triangle in triangles:
						face = bm.faces.new([verts[index] for index in triangle])
						face.normal_update()
						if face.normal.z < 0:
							face.normal_flip()
						faces.append(face)
					if offset > 0:
						normal = sum((face.normal for face in faces), Vector()).normalized()
						vect = normal * offset if self.extrusionAxis == 'NORMAL' else Vector((0, 0, offset))
						extruded = bmesh.ops.extrude_face_region(bm, geom=faces)
						new_verts = [elem for elem in extruded['geom'] if isinstance(elem, bmesh.types.BMVert)]
						if self.elevSource == 'OBJ':
							z = max(vertex.co.z for vertex in new_verts) + offset
							for vertex in new_verts:
								vertex.co.z = z
						else:
							bmesh.ops.translate(bm, verts=new_verts, vec=vect)
					continue

				# EXTRACT 3D GEOM

				geom = [] #will contains a list of 3d points

				#Find first and last part index
				idx1 = partsIdx[j]
				if j+1 == nbParts:
					idx2 = nbPts
				else:
					idx2 = partsIdx[j+1]

				#Build 3d geom
				for k, pt in enumerate(pts[idx1:idx2]):

					if self.elevSource == 'OBJ':
						rcHit = rayCaster.rayCast(x=pt[0]-dx, y=pt[1]-dy)
						z = rcHit.loc.z #will be automatically set to zero if not rcHit.hit

					elif self.elevSource == 'FIELD':
						try:
							z = float(record[zFieldIdx])
						except Exception as e:
							log.warning('Cannot extract elevation value for feature {} : {}'.format(i, e))
							z = 0 #null values will be set to zero

					elif self.elevSource == 'MANUAL':
						z = self.manualElevation

					elif partType[-1] == 'Z' and self.elevSource == 'GEOM':
						z = shape.z[idx1:idx2][k]

					else:
						z = 0

					geom.append((pt[0], pt[1], z + self.layerElevation + (self.featureStart + i) * self.verticalGap))

				#Shift coords
				geom = [(pt[0]-dx, pt[1]-dy, pt[2]) for pt in geom]


				# BUILD BMESH

				# POINTS
				if (partType == 'PointZ' or partType == 'Point'):
					if self.pointMarkers:
						for pt in geom:
							marker = bmesh.ops.create_uvsphere(bm, u_segments=12, v_segments=8,
								radius=self.pointMarkerDiameter / 2)
							bmesh.ops.translate(bm, verts=marker['verts'], vec=pt)
					else:
						vert = [bm.verts.new(pt) for pt in geom]
						if offset > 0:
							result = bmesh.ops.extrude_vert_indiv(bm, verts=vert)
							bmesh.ops.translate(bm, verts=result['verts'], vec=(0, 0, offset))

				# LINES
				if (partType == 'PolyLine' or partType == 'PolyLineZ'):
					if self.lineTubes and offset <= 0:
						_add_line_tube(bm, geom, self.lineDiameter)
					else:
						verts = [bm.verts.new(pt) for pt in geom]
						edges = [bm.edges.new((verts[k], verts[k + 1])) for k in range(len(verts) - 1)]
						if offset > 0:
							result = bmesh.ops.extrude_edge_only(bm, edges=edges)
							verts = [elem for elem in result['geom'] if isinstance(elem, bmesh.types.BMVert)]
							bmesh.ops.translate(bm, verts=verts, vec=(0, 0, offset))

				# NGONS
				if (partType == 'Polygon' or partType == 'PolygonZ'):
					#According to the shapefile spec, polygons points are clockwise and polygon holes are counterclockwise
					#in Blender face is up if points are in anticlockwise order
					geom.reverse() #face up
					geom.pop() #exlude last point because it's the same as first pt
					if len(geom) >= 3: #needs 3 points to get a valid face
						verts = [bm.verts.new(pt) for pt in geom]
						face = bm.faces.new(verts)
						#update normal to avoid null vector
						face.normal_update()
						if face.normal.z < 0: #this is a polygon hole, bmesh cannot handle polygon hole
							pass #TODO
						#Extrusion
						if offset > 0:
							#build translate vector
							if self.extrusionAxis == 'NORMAL':
								normal = face.normal
								vect = normal * offset
							elif self.extrusionAxis == 'Z':
								vect = (0, 0, offset)
							faces = bmesh.ops.extrude_discrete_faces(bm, faces=[face]) #return {'faces': [BMFace]}
							verts = faces['faces'][0].verts
							if self.elevSource == 'OBJ':
								# Making flat roof (TODO add an user input parameter to setup this behaviour)
								z = max([v.co.z for v in verts]) + offset #get max z coord
								for v in verts:
									v.co.z = z
							else:
								##result = bmesh.ops.extrude_face_region(bm, geom=[face]) #return dict {"geom":[BMVert, BMEdge, BMFace]}
								##verts = [elem for elem in result['geom'] if isinstance(elem, bmesh.types.BMVert)] #geom type filter
								bmesh.ops.translate(bm, verts=verts, vec=vect)


			if self.separateObjects:

				name = shpName
				if self.fieldObjName:
					value = record[nameFieldIdx]
					if value is not None:
						name = str(value).strip() or shpName

				#Calc bmesh bbox
				_bbox = getBBOX.fromBmesh(bm)

				#Calc bmesh geometry origin and translate coords according to it
				#then object location will be set to initial bmesh origin
				#its a work around to bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY')
				ox, oy, oz = _bbox.center
				oz = _bbox.zmin
				bmesh.ops.translate(bm, verts=bm.verts, vec=(-ox, -oy, -oz))

				#Create new mesh from bmesh
				mesh = bpy.data.meshes.new(name)
				bm.to_mesh(mesh)
				bm.clear()

				#Validate new mesh
				mesh.validate(verbose=False)

				#Place obj
				obj = bpy.data.objects.new(name, mesh)
				shapefile_props = dict(zip(fieldsNames, record))
				_geopackage_category_collection(layer, categories, category_collections, shapefile_props).objects.link(obj)
				context.view_layer.objects.active = obj
				obj.select_set(True)
				obj.location = (ox, oy, oz)

				# bpy operators can be very cumbersome when scene contains lot of objects
				# because it cause implicit scene updates calls
				# so we must avoid using operators when created many objects with the 'separate objects' option)
				##bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY')

				#write attributes data and build properties dict for IFC Psets
				for field, value in _prepare_pset_properties(shapefile_props).items():
					if value is not None:
						# Blender object properties have a narrower integer range than IFC.
						obj[field] = float(value) if type(value) is int else value

				# Assign IFC properties if enabled
				if self.ifcClass:
					group_options = {'property_groups': shp.groups,
						'include_geopackage_fid': self.includeGeoPackageFid} if is_geopackage(self.filepath) else {}
					if not assign_ifc_class_to_object(obj, self.ifcClass, self.ifcPredefinedType, self.ifcUserDefinedType, properties=shapefile_props, sync_placement=True, pset_name=self.psetName, **group_options):
						ifc_failures += 1
						break

				# Reuse a single material and IFC style for each distinct field value.
				if qgis_style is not None or (self.useRandomColor and colorFieldIdx is not None):
					try:
						if qgis_style is not None:
							if qgis_color_field_idx is None:
								field_value = shpName
								field_name = 'QGIS layer'
								color = qgis_style['colors'][None]
							else:
								field_value = record[qgis_color_field_idx]
								if isinstance(field_value, bytes):
									field_value = field_value.decode('utf-8', errors='replace').strip()
								elif field_value is None:
									field_value = ''
								else:
									field_value = str(field_value)
								field_name = qgis_style['field']
								color = qgis_style['colors'].get(field_value)
								if color is None:
									raise ValueError('No QGIS category color for %s=%r' % (field_name, field_value))
						else:
							field_value = record[colorFieldIdx]
							if isinstance(field_value, bytes):
								field_value = field_value.decode('utf-8', errors='replace').strip()
							elif field_value is None:
								field_value = ""
							else:
								field_value = str(field_value)
							field_name = self.fieldColorName
							color = _get_color_for_field_value(field_value, colorMap)
						material = colorMaterials.get(field_value)
						if material is None:
							material = assign_blender_material(obj, color, field_name, field_value)
							colorMaterials[field_value] = material
						elif obj.data.materials:
							obj.data.materials[0] = material
						else:
							obj.data.materials.append(material)
						tool = _get_bonsai_tool()
						if tool is not None and self.ifcClass and tool.Ifc.get() is not None:
							element = tool.Ifc.get_entity(obj)
							if element is None:
								raise RuntimeError("Imported object is not linked to an IFC element")
							_assign_ifc_surface_style(tool.Ifc.get(), element, material, tool)
					except Exception:
						log.error("Failed to apply field color", exc_info=True)
						ifc_failures += 1
						break

			elif self.fieldExtrudeName or self.manualExtrusion > 0:
				#Join to final bmesh (use from_mesh method hack)
				buff = bpy.data.meshes.new(".temp")
				bm.to_mesh(buff)
				finalBm.from_mesh(buff)
				bpy.data.meshes.remove(buff)
				bm.clear()

		#Write back the whole mesh
		if not self.separateObjects:

			mesh = bpy.data.meshes.new(shpName)

			if self.fieldExtrudeName or self.manualExtrusion > 0:
				bm.free()
				bm = finalBm

			if prefs.mergeDoubles:
				bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001)
			bm.to_mesh(mesh)

			#Finish
			#mesh.update(calc_edges=True)
			mesh.validate(verbose=False) #return true if the mesh has been corrected
			obj = bpy.data.objects.new(shpName, mesh)
			context.scene.collection.objects.link(obj)
			context.view_layer.objects.active = obj
			obj.select_set(True)
			bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY')

			# Assign IFC properties if enabled (no individual shapefile record for merged object)
			if self.ifcClass:
				if not assign_ifc_class_to_object(obj, self.ifcClass, self.ifcPredefinedType, self.ifcUserDefinedType, sync_placement=True):
					ifc_failures += 1

		#free the bmesh
		bm.free()
		if ifc_failures:
			self.report({'ERROR'}, "IFC assignment or coloring failed; model may be partially changed. Undo and check logs")
			return {'CANCELLED'}

		t = perf_clock() - t0
		log.info('Build in %f seconds' % t)

		#Adjust grid size
		if prefs.adjust3Dview:
			bbox.shift(-dx, -dy) #convert shapefile bbox in 3d view space
			adjust3Dview(context, bbox)


		return {'FINISHED'}

class IMPORTGIS_OT_shapefile_batch_file_dialog(Operator):
	"""Select multiple shp files and start batch import"""

	bl_idname = "importgis.shapefile_batch_file_dialog"
	bl_description = 'Import shapefile and GeoJSON layers'
	bl_label = "Import Vector Layers"
	bl_options = {'INTERNAL'}

	directory: StringProperty(
		name="Directory",
		description="Directory of selected files",
		subtype='DIR_PATH')

	files: bpy.props.CollectionProperty(
		type=bpy.types.OperatorFileListElement,
		options={'HIDDEN'})

	filter_glob: StringProperty(
			default = "*.shp;*.geojson;*.json",
			options = {'HIDDEN'} )

	def invoke(self, context, event):
		context.window_manager.fileselect_add(self)
		return {'RUNNING_MODAL'}

	def draw(self, context):
		layout = self.layout
		layout.label(text="Select shapefiles or GeoJSON files")
		layout.label(text="Options will be available after selection")

	def execute(self, context):
		global _batch_files
		_batch_files = []
		for file_entry in self.files:
			if file_entry.name.lower().endswith(('.shp', '.geojson', '.json')):
				_batch_files.append(os.path.join(self.directory, file_entry.name))
		if not _batch_files:
			self.report({'ERROR'}, "Select a shapefile or GeoJSON file")
			return {'CANCELLED'}
		bpy.ops.importgis.shapefile_batch_props_dialog('INVOKE_DEFAULT')
		return{'FINISHED'}


def _batch_common_fields(filepaths, numeric=False):
	"""Fields shared by all files; numeric choices must be numeric in every file."""
	common = None
	for path in filepaths:
		if is_geopackage(path):
			field_definitions = geopackage_layer_metadata(path)['fields']
		else:
			with _vector_reader(path) as shp:
				field_definitions = _vector_fields(shp)
		fields = {field[0] for field in field_definitions
			if not numeric or field[1] in ('N', 'F', 'L')}
		common = fields if common is None else common & fields
	return sorted(common or ())


# Blender keeps references to enum strings returned by callbacks.
_batch_field_items = {}


def _batch_field_choices(numeric=False):
	try:
		fields = _batch_common_fields(_batch_files, numeric=numeric)
	except Exception as exc:
		log.warning('Unable to read batch fields: %s', exc)
		fields = []
	key = (tuple(_batch_files), numeric, tuple(fields))
	if key not in _batch_field_items:
		_batch_field_items[key] = [(name, name, 'Field shared by all selected files') for name in fields]
	return _batch_field_items[key]


def _layer_field_choices(item, numeric=False, include_default=False):
	try:
		fields = _batch_common_fields([item.filepath], numeric=numeric)
	except Exception as exc:
		log.warning('Unable to read layer fields: %s', exc)
		fields = []
	key = ('layer-fields', item.filepath, numeric, include_default, tuple(fields))
	if key not in _batch_field_items:
		items = [('__DEFAULT__', 'Layer name', 'Use the layer name')] if include_default else []
		_batch_field_items[key] = items + [(name, name, '') for name in fields]
	return _batch_field_items[key]


def _layer_numeric_fields(item, context):
	return _layer_field_choices(item, numeric=True)


def _layer_color_fields(item, context):
	return _layer_field_choices(item)


def _layer_name_fields(item, context):
	return _layer_field_choices(item, include_default=True)


class IMPORTGIS_PG_layer_settings(bpy.types.PropertyGroup):
	filepath: StringProperty(options={'HIDDEN'})
	enabled: BoolProperty(name='Import', default=True)
	stackOrder: IntProperty(name='Order', description='Smaller numbers are placed higher in the layer stack', min=1, default=1)
	showOverrides: BoolProperty(name='Layer overrides', default=False, options={'SKIP_SAVE'})
	overrideIfc: BoolProperty(name='IFC class', default=False)
	overrideName: BoolProperty(name='Object name', default=False)
	overrideExtrusion: BoolProperty(name='Extrusion', default=False)
	overrideMarkers: BoolProperty(name='Point markers', default=False)
	overrideMarkerDiameter: BoolProperty(name='Marker diameter', default=False)
	overrideColor: BoolProperty(name='Colors', default=False)
	ifcClass: EnumProperty(name='IFC class', items=_ifc_class_items)
	ifcPredefinedType: StringProperty(name='Predefined type', default='')
	ifcUserDefinedType: StringProperty(name='User-defined type', default='')
	nameField: EnumProperty(name='Object name', items=_layer_name_fields)
	extrusionMode: EnumProperty(name='Extrusion', items=(
		('NONE', 'None', ''), ('MANUAL', 'Manual', ''), ('FIELD', 'Attribute', '')))
	extrusionField: EnumProperty(name='Extrusion field', items=_layer_numeric_fields)
	manualExtrusion: FloatProperty(name='Distance', unit='LENGTH', min=0, default=0)
	extrusionAxis: EnumProperty(name='Axis', items=(('Z', 'Z axis', ''), ('NORMAL', 'Normal', '')), default='Z')
	pointMarkers: BoolProperty(name='3D point markers', default=False)
	pointMarkerDiameter: FloatProperty(name='Diameter', unit='LENGTH', default=1.0, min=0.000001)
	colorMode: EnumProperty(name='Colors', items=(('NONE', 'None', ''),
		('RANDOM', 'Random by attribute', ''), ('QGIS', 'QGIS style colors', '')))
	colorField: EnumProperty(name='Color field', items=_layer_color_fields)


def _effective_layer_options(operator, item, qgis_colors):
	options = {
		'pointMarkers': operator.pointMarkers,
		'pointMarkerDiameter': operator.pointMarkerDiameter,
		'lineTubes': operator.lineTubes,
		'lineDiameter': operator.lineDiameter,
		'manualExtrusion': operator.manualExtrusion if operator.useFieldExtrude and operator.fieldExtrudeName == '__MANUAL__' else 0,
		'fieldExtrudeName': operator.fieldExtrudeName if operator.useFieldExtrude and operator.fieldExtrudeName != '__MANUAL__' else '',
		'fieldObjName': operator.fieldObjName if operator.separateObjects and operator.useFieldName else '',
		'extrusionAxis': operator.extrusionAxis,
		'ifcClass': operator.ifcClass if operator.assignIFC else '',
		'ifcPredefinedType': '',
		'ifcUserDefinedType': '',
		'useRandomColor': operator.separateObjects and operator.useRandomColor and not qgis_colors,
		'useQGISColor': qgis_colors,
		'fieldColorName': operator.fieldColorName if operator.separateObjects and operator.useRandomColor and not qgis_colors else '',
	}
	if not item:
		return options
	if item.overrideMarkers:
		options['pointMarkers'] = item.pointMarkers
	if item.overrideMarkerDiameter:
		options['pointMarkerDiameter'] = item.pointMarkerDiameter
	if item.overrideExtrusion:
		options.update(manualExtrusion=item.manualExtrusion if item.extrusionMode == 'MANUAL' else 0,
			fieldExtrudeName=item.extrusionField if item.extrusionMode == 'FIELD' else '',
			extrusionAxis=item.extrusionAxis)
	if item.overrideName:
		options['fieldObjName'] = item.nameField if item.nameField != '__DEFAULT__' else ''
	if item.overrideIfc:
		options.update(ifcClass=item.ifcClass if operator.assignIFC else '',
			ifcPredefinedType='', ifcUserDefinedType='')
	if item.overrideColor:
		options.update(useRandomColor=item.colorMode == 'RANDOM', useQGISColor=item.colorMode == 'QGIS',
			fieldColorName=item.colorField if item.colorMode == 'RANDOM' else '')
	return options


class IMPORTGIS_OT_shapefile_batch_props_dialog(Operator):
	"""Batch shapefile importer properties dialog"""

	bl_idname = "importgis.shapefile_batch_props_dialog"
	bl_description = 'Import shapefile and GeoJSON layers'
	bl_label = "Import Vector Layers"
	bl_options = {"INTERNAL"}
	crsPreview: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	crsMatches: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	projectCRS: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	suggestedCRS: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	georefIFC: BoolProperty(default=True, options={'HIDDEN'})
	placementMode: EnumProperty(name='IFC placement', items=_PLACEMENT_MODES, default='MAP', options={'SKIP_SAVE'})
	overrideTarget: BoolProperty(name='Choose a different target CRS', options={'SKIP_SAVE'})
	targetCRS: StringProperty(name='IFC target CRS', options={'SKIP_SAVE'})
	confirmCRS: BoolProperty(name='I verified the source CRS in QGIS', options={'SKIP_SAVE'})
	showCRSDetails: BoolProperty(name='Coordinate details', default=False, options={'SKIP_SAVE'})
	perLayerSettings: BoolProperty(name='Layer overrides', default=False, options={'SKIP_SAVE'})
	layerSettings: bpy.props.CollectionProperty(type=IMPORTGIS_PG_layer_settings, options={'SKIP_SAVE'})
	includeGeoPackageFid: BoolProperty(name='Include GeoPackage fid in IFC', default=False)

	#special function to auto redraw an operator popup called through invoke_props_dialog
	def check(self, context):
		return True

	def listFields(self, context):
		return _batch_field_choices()

	def listNumericFields(self, context):
		return _batch_field_choices(numeric=True)

	def listExtrusionChoices(self, context):
		fields = _batch_field_choices(numeric=True)
		key = ('batch-extrusion', tuple(_batch_files), tuple(item[0] for item in fields))
		if key not in _batch_field_items:
			_batch_field_items[key] = [('__MANUAL__', 'Manual', 'Enter one extrusion distance')] + fields
		return _batch_field_items[key]

	def listPredefCRS(self, context):
		return PredefCRS.getEnumItems()

	def listObjects(self, context):
		objs = []
		for index, object in enumerate(bpy.context.scene.objects):
			if object.type == 'MESH':
				objs.append((object.name, object.name, "Object named " + object.name))
		return objs

	reprojection: BoolProperty(
			name="Specifiy shapefile CRS",
			description="Specifiy shapefile CRS if it's different from scene CRS",
			default=False )

	shpCRS: EnumProperty(
		name = "Shapefile CRS",
		description = "Choose a Coordinate Reference System",
		items = listPredefCRS)

	vertsElevSource: EnumProperty(
			name="Elevation source",
			description="Select the source of vertices z value",
			items=[
			('NONE', 'None', "Flat geometry"),
			('GEOM', 'Geometry', "Use z value from shape geometry if exists"),
			('FIELD', 'Field', "Extract z elevation value from an attribute field"),
			('OBJ', 'Object', "Get z elevation value from an existing ground mesh"),
			('MANUAL', 'Manual', "Enter one base elevation for all imported features"),
			],
			default='GEOM')
	manualElevation: FloatProperty(name='Base elevation', unit='LENGTH',
		description='Set the same base Z for all imported features, before any extrusion')
	pointMarkers: BoolProperty(name='Convert points to 3D markers', default=True, options={'SKIP_SAVE'},
		description='Represent each point as a solid sphere; point extrusion is ignored')
	pointMarkerDiameter: FloatProperty(name='Marker diameter', unit='LENGTH', default=1.0, min=0.000001,
		description='Diameter of the sphere centered on each source point')
	lineTubes: BoolProperty(name='3D lines', default=True, options={'SKIP_SAVE'},
		description='Show lines as six-sided tubes; line extrusion takes precedence')
	lineDiameter: FloatProperty(name='Line diameter', unit='LENGTH', default=0.1, min=0.000001,
		description='Diameter of the tube centered on each source line')
	useVerticalGap: BoolProperty(name='Vertical gap', default=True,
		description='Offset layers or features vertically')
	gapMode: EnumProperty(name='Gap applies to', items=(
		('LAYER', 'Layers', 'Place each layer at a different elevation'),
		('FEATURE', 'Features', 'Place each feature at a different elevation')), default='LAYER', options={'SKIP_SAVE'})
	verticalGap: FloatProperty(name='Gap', unit='LENGTH', min=0, default=0,
		description='Vertical distance between layers or features; changes exported geometry elevations')

	objElevLst: EnumProperty(
		name="Elev. object",
		description="Choose the mesh from which extract z elevation",
		items=listObjects )

	fieldElevName: EnumProperty(name="Elevation field", description="Numeric field shared by all selected files", items=listNumericFields)
	manualExtrusion: FloatProperty(name='Extrusion distance', description='Extrusion distance for all features', unit='LENGTH', min=0, default=0)
	useFieldExtrude: BoolProperty(name="Extrusion", description="Extrude using a manual distance or a numeric field shared by all selected files", default=True)
	fieldExtrudeName: EnumProperty(name="Source", description="Choose a manual distance or a numeric field", items=listExtrusionChoices)
	extrusionChoice: EnumProperty(name='Extrusion', items=_extrusion_choices,
		update=_update_extrusion_choice, options={'SKIP_SAVE'})
	extrusionAxis: EnumProperty(name="Extrude along", items=[('Z', 'Z axis', 'Extrude along Z axis'), ('NORMAL', 'Normal', 'Extrude along face normal')], default='Z')
	useFieldName: BoolProperty(name="Object name from field", description="Use a field shared by all selected files", default=False)
	fieldObjName: EnumProperty(name="Name field", description="Field shared by all selected files", items=listFields)
	useRandomColor: BoolProperty(name="Random color by field", description="Assign random colors based on field values", default=False)
	fieldColorName: EnumProperty(name="Color field", description="Field shared by all selected files", items=listFields)
	colorSource: EnumProperty(name='Color source', items=(
		('RANDOM', 'Random by attribute', 'Assign colors according to attribute values'),
		('QGIS', 'QGIS style colors', 'Use saved QGIS symbol or category colors'),
	), default='RANDOM')

	separateObjects: BoolProperty(
			name="Separate objects",
			description="Warning : can be very slow with lot of features",
			default=False )

	assignIFC: BoolProperty(
			name="Create IFC elements",
			description="Assign IFC class to imported objects for Bonsai/BlenderBIM",
			default=True )

	ifcClass: EnumProperty(
			name="IFC Class",
			description="Choose an IFC class from the active project's schema",
			items=_ifc_class_items )

	ifcPredefinedType: StringProperty(
			name="IFC Predefined Type",
			description="IFC predefined type (optional)",
			default="" )

	ifcUserDefinedType: StringProperty(
			name="IFC User Defined Type",
			description="IFC user defined type (optional)",
			default="" )

	psetName: StringProperty(
			name="Property set name",
			description="IFC property set for shapefile attributes (blank uses the default)",
			default="Pset_GIS_Attributes" )

	def draw(self, context):
		scn = context.scene
		layout = self.layout

		geopackage = bool(_batch_files) and all(is_geopackage(path) for path in _batch_files)
		_draw_geometry_options(self, layout, vertical_gap=True)

		objects = layout.box()
		objects.label(text='Objects and appearance')
		objects.prop(self, 'separateObjects')
		if self.separateObjects:
			row = objects.row(align=True)
			row.prop(self, 'useFieldName')
			if self.useFieldName:
				row.prop(self, 'fieldObjName', text='')
			row = objects.row(align=True)
			row.prop(self, 'useRandomColor', text='Apply colors' if geopackage else 'Random color by field')
			if self.useRandomColor:
				if geopackage:
					row.prop(self, 'colorSource', text='')
				if not geopackage or self.colorSource == 'RANDOM':
					row.prop(self, 'fieldColorName', text='')

		ifc = layout.box()
		ifc.prop(self, 'assignIFC')
		if self.assignIFC:
			ifc.prop(self, 'ifcClass')
			if geopackage and self.separateObjects:
				ifc.prop(self, 'includeGeoPackageFid')
			if self.separateObjects and not geopackage:
				ifc.prop(self, 'psetName')

		if geopackage:
			layers = layout.box()
			header = layers.row(align=True)
			header.prop(self, 'perLayerSettings', text='GeoPackage layers',
				icon='TRIA_DOWN' if self.perLayerSettings else 'TRIA_RIGHT', emboss=False)
			header.label(text='%d / %d selected' % (
				sum(1 for item in self.layerSettings if item.enabled), len(self.layerSettings)))
			if self.perLayerSettings and self.useVerticalGap and self.gapMode == 'LAYER':
				layers.label(text='Stack order: 1 is highest', icon='SORTSIZE')
			for item in sorted(self.layerSettings, key=lambda item: item.stackOrder) if self.perLayerSettings else ():
				row = layers.row(align=True)
				row.prop(item, 'enabled', text='')
				if self.useVerticalGap and self.gapMode == 'LAYER':
					row.prop(item, 'stackOrder', text='')
				if self.perLayerSettings:
					row.prop(item, 'showOverrides', text=split_layer(item.filepath)[1],
						icon='TRIA_DOWN' if item.showOverrides else 'TRIA_RIGHT', emboss=False)
					if not item.enabled or not item.showOverrides:
						continue
					box = layers.box()
					if self.assignIFC:
						box.prop(item, 'overrideIfc')
						if item.overrideIfc:
							box.prop(item, 'ifcClass')
					if self.separateObjects:
						box.prop(item, 'overrideName')
						if item.overrideName:
							box.prop(item, 'nameField')
					box.prop(item, 'overrideExtrusion')
					if item.overrideExtrusion:
						row = box.row(align=True)
						row.prop(item, 'extrusionMode')
						if item.extrusionMode == 'MANUAL':
							row.prop(item, 'manualExtrusion')
						elif item.extrusionMode == 'FIELD':
							row.prop(item, 'extrusionField', text='')
						if item.extrusionMode != 'NONE':
							row.prop(item, 'extrusionAxis', text='')
					box.prop(item, 'overrideMarkers')
					if item.overrideMarkers:
						box.prop(item, 'pointMarkers')
					box.prop(item, 'overrideMarkerDiameter')
					if item.overrideMarkerDiameter:
						box.prop(item, 'pointMarkerDiameter')
					if self.separateObjects:
						box.prop(item, 'overrideColor')
						if item.overrideColor:
							row = box.row(align=True)
							row.prop(item, 'colorMode')
							if item.colorMode == 'RANDOM':
								row.prop(item, 'colorField', text='')
				else:
					row.label(text=split_layer(item.filepath)[1])

		geoscn = GeoScene()
		if self.assignIFC and self.georefIFC:
			_draw_ifc_crs(self)
			return
		_draw_crs_preview(layout, self.crsPreview, self)
		if _batch_files and all(is_geojson(path) or is_geopackage(path) for path in _batch_files):
			georefManagerLayout(self, context)
			return
		if geoscn.isPartiallyGeoref:
			layout.prop(self, 'reprojection')
			if self.reprojection:
				self.shpCRSInputLayout(context)
		else:
			self.shpCRSInputLayout(context)
		georefManagerLayout(self, context)

	def shpCRSInputLayout(self, context):
		layout = self.layout
		row = layout.row(align=True)
		split = row.split(factor=0.35, align=True)
		split.label(text='CRS:')
		split.prop(self, "shpCRS", text='')
		row.operator("bgis.add_predef_crs", text='', icon='ADD')

	def invoke(self, context, event):
		if _batch_files and all(is_geopackage(path) for path in _batch_files):
			# Preserve individual feature attributes and make point layers visible.
			self.separateObjects = True
			self.pointMarkers = True
			self.layerSettings.clear()
			self.perLayerSettings = False
			try:
				for index, path in enumerate(_batch_files, 1):
					item = self.layerSettings.add()
					item.filepath = path
					# The first alphabetical layer belongs at the bottom of the stack.
					item.stackOrder = len(_batch_files) - index + 1
					item.ifcClass = self.ifcClass
					item.pointMarkers = self.pointMarkers
					item.pointMarkerDiameter = self.pointMarkerDiameter
			except Exception as exc:
				self.layerSettings.clear()
				self.report({'ERROR'}, 'Cannot inspect GeoPackage layers: %s' % exc)
				return {'CANCELLED'}
		_init_extrusion_choice(self, context)
		_init_crs_dialog(self, _batch_files, context.scene)
		return context.window_manager.invoke_props_dialog(self, width=620)

	def execute(self, context):
		global _batch_files
		per_layer = bool(self.layerSettings)
		layer_configs = {item.filepath: item for item in self.layerSettings if item.enabled}
		selected_files = _selected_layer_files(_batch_files, self.layerSettings)
		if (not per_layer and self.gapMode == 'LAYER' and selected_files
				and all(is_geopackage(path) for path in selected_files)):
			selected_files.reverse()
		if not selected_files:
			self.report({'ERROR'}, 'Select at least one layer to import')
			return {'CANCELLED'}
		ignored_layers = []
		importable_files = []
		for path in selected_files:
			if is_geopackage(path):
				try:
					_vector_reader(path)
				except NoGeometryError:
					ignored_layers.append(split_layer(path)[-1])
					continue
			importable_files.append(path)
		selected_files = importable_files
		if not selected_files:
			_batch_files = []
			self.report({'WARNING'}, 'No geometry found; ignored GeoPackage layer(s): %s' % ', '.join(ignored_layers))
			return {'FINISHED'}
		qgis_colors = (self.separateObjects and self.useRandomColor and self.colorSource == 'QGIS'
			and all(is_geopackage(path) for path in selected_files))
		layer_options_by_path = {}
		try:
			for path in selected_files:
				if len(selected_files) > 1:
					_validate_shapefile_text(path)
				if self.assignIFC:
					_validate_ifc_geometry(path, self.separateObjects)
				item = layer_configs.get(path) if per_layer else None
				options = _effective_layer_options(self, item, qgis_colors)
				layer_options_by_path[path] = options
				if len(selected_files) > 1 and not (self.assignIFC and self.georefIFC):
					_vector_reader(path)
				fields = geopackage_layer_metadata(path)['fields'] if is_geopackage(path) else _vector_fields(_vector_reader(path))
				names = {field[0] for field in fields}
				numeric = {field[0] for field in fields if field[1] in ('N', 'F', 'L')}
				layer_name = split_layer(path)[-1] if is_geopackage(path) else os.path.basename(path)
				if self.vertsElevSource == 'FIELD' and self.fieldElevName not in numeric:
					raise ValueError('Choose a numeric elevation field for ' + layer_name)
				if options['fieldExtrudeName'] and options['fieldExtrudeName'] not in numeric:
					raise ValueError('Choose a numeric extrusion field for ' + layer_name)
				if (not item or not item.overrideExtrusion) and self.useFieldExtrude and self.fieldExtrudeName != '__MANUAL__' and not options['fieldExtrudeName']:
					raise ValueError('Choose an extrusion field for ' + layer_name)
				if item and item.overrideExtrusion and item.extrusionMode == 'FIELD' and not options['fieldExtrudeName']:
					raise ValueError('Choose an extrusion field for ' + layer_name)
				if options['fieldObjName'] and options['fieldObjName'] not in names:
					raise ValueError('Choose a valid object name field for ' + layer_name)
				if item and item.overrideName and not item.nameField:
					raise ValueError('Choose an object name field for ' + layer_name)
				if (not item or not item.overrideName) and self.separateObjects and self.useFieldName and not options['fieldObjName']:
					raise ValueError('Choose an object name field for ' + layer_name)
				if item and item.overrideName and not self.separateObjects:
					raise ValueError('Object name overrides require separate objects')
				if options['useRandomColor'] and (not self.separateObjects or options['fieldColorName'] not in names):
					raise ValueError('Choose a color field and separate objects for ' + layer_name)
				if options['useQGISColor']:
					if not self.separateObjects:
						raise ValueError('QGIS colors require separate objects')
					geopackage_layer_style(path)
		except (ValueError, OSError) as exc:
			self.report({'ERROR'}, str(exc))
			return {'CANCELLED'}

		if self.vertsElevSource == 'OBJ':
			if not self.objElevLst:
				self.report({'ERROR'}, "No elevation object")
				return {'CANCELLED'}
			else:
				objElevName = self.objElevLst
		else:
			objElevName = ''

		geoscn = GeoScene()
		if geoscn.isBroken:
			self.report({'ERROR'}, "Scene georef is broken, please fix it beforehand")
			return {'CANCELLED'}

		if geoscn.hasCRS:
			if self.reprojection:
				shpCRS = self.shpCRS
			else:
				shpCRS = geoscn.crs
		else:
			shpCRS = self.shpCRS
		target = ''
		sources = {}
		if self.assignIFC and self.georefIFC:
			try:
				target, sources = _ifc_crs_plan(self, selected_files, context.scene)
			except (ValueError, OSError) as exc:
				self.report({'ERROR'}, str(exc))
				return {'CANCELLED'}

		errors = []
		imported = 0
		feature_start = 0
		vertical_gap = self.verticalGap if self.useVerticalGap else 0
		for layer_index, filepath in enumerate(selected_files):
			try:
				layer_options = layer_options_by_path[filepath]
				tool = _get_bonsai_tool() if self.assignIFC and is_geopackage(filepath) else None
				model = tool.Ifc.get() if tool is not None else None
				previous_objects = set(bpy.data.objects) if model is not None else set()
				if vertical_gap and self.gapMode == 'FEATURE':
					with _vector_reader(filepath) as reader:
						feature_count = reader.numRecords
				result = bpy.ops.importgis.shapefile(
					filepath=filepath,
					shpCRS=sources.get(filepath, shpCRS),
					targetCRS=target,
					placementMode=self.placementMode,
					elevSource=self.vertsElevSource,
					manualElevation=self.manualElevation,
					verticalGap=vertical_gap if self.gapMode == 'FEATURE' else 0,
					layerElevation=(len(selected_files) - layer_index - 1) * vertical_gap if self.gapMode == 'LAYER' else 0,
					featureStart=feature_start,
					fieldElevName=self.fieldElevName if self.vertsElevSource == 'FIELD' else '',
					objElevName=objElevName,
					separateObjects=self.separateObjects,
					psetName='Pset_GIS_Attributes' if is_geopackage(filepath) else self.psetName,
					includeGeoPackageFid=self.includeGeoPackageFid if is_geopackage(filepath) else False,
					**layer_options)
				if 'FINISHED' in result:
					if model is not None:
						_group_geopackage_objects(model, tool, filepath, set(bpy.data.objects) - previous_objects)
					imported += 1
					if vertical_gap and self.gapMode == 'FEATURE':
						feature_start += feature_count
				else:
					errors.append(os.path.basename(filepath))
					break
			except Exception as e:
				log.error('Batch shapefile import fails for %s', filepath, exc_info=True)
				errors.append(os.path.basename(filepath))
				break

		_batch_files = []

		if errors:
			message = "Imported %i file(s); stopped on %s. Check logs and undo if IFC changed" % (imported, ', '.join(errors))
			if ignored_layers:
				message += '; ignored no-geometry layer(s): ' + ', '.join(ignored_layers)
			self.report({'ERROR'}, message)
			return {'CANCELLED'}
		elif ignored_layers:
			self.report({'WARNING'}, 'Successfully imported %i layer(s); ignored layer(s) with no geometry: %s' % (imported, ', '.join(ignored_layers)))
		else:
			self.report({'INFO'}, "Successfully imported %i layer(s)" % imported)

		return{'FINISHED'}


_gpkg_layer_items = {}


def _show_geopackage_import_options():
	return bpy.ops.importgis.shapefile_batch_props_dialog('INVOKE_DEFAULT')


class IMPORTGIS_OT_geopackage_select(Operator):
	"""Select a GeoPackage and its feature layers."""
	bl_idname = "importgis.geopackage_select"
	bl_label = "Import GeoPackage"
	bl_options = {'INTERNAL'}

	filepath: StringProperty(subtype='FILE_PATH')
	filter_glob: StringProperty(default="*.gpkg", options={'HIDDEN'})

	def invoke(self, context, event):
		context.window_manager.fileselect_add(self)
		return {'RUNNING_MODAL'}

	def execute(self, context):
		global _batch_files
		try:
			found = geopackage_layers(self.filepath)
			if not found:
				raise ValueError('This GeoPackage contains no feature layers')
			_batch_files = [self.filepath + '|layer=' + row[0] for row in found]
			_show_geopackage_import_options()
		except Exception as exc:
			self.report({'ERROR'}, str(exc))
			return {'CANCELLED'}
		return {'FINISHED'}


class IMPORTGIS_OT_geopackage_layer(Operator):
	bl_idname = "importgis.geopackage_layer"
	bl_label = "Choose GeoPackage Layers"
	bl_options = {'INTERNAL'}

	filepath: StringProperty(options={'HIDDEN'})

	def list_layers(self, context):
		try:
			names = tuple(row[0] for row in geopackage_layers(self.filepath))
		except Exception:
			log.warning('Cannot read GeoPackage layers', exc_info=True)
			return []
		if names not in _gpkg_layer_items:
			_gpkg_layer_items[names] = [('ALL', 'All feature layers', 'Import every feature layer')]
			_gpkg_layer_items[names].extend(('LAYER:' + name, name, '') for name in names)
		return _gpkg_layer_items[names]

	layer: EnumProperty(name="Layer", items=list_layers)

	def invoke(self, context, event):
		self.layer = 'ALL'
		return context.window_manager.invoke_props_dialog(self)

	def execute(self, context):
		global _batch_files
		try:
			names = [row[0] for row in geopackage_layers(self.filepath)]
		except Exception as exc:
			self.report({'ERROR'}, 'Cannot read GeoPackage layers: %s' % exc)
			return {'CANCELLED'}
		if self.layer == 'ALL':
			selected = names
		elif self.layer.startswith('LAYER:') and self.layer[6:] in names:
			selected = [self.layer[6:]]
		else:
			selected = []
		if not selected:
			self.report({'ERROR'}, 'Choose a feature layer')
			return {'CANCELLED'}
		_batch_files = [self.filepath + '|layer=' + name for name in selected]
		_show_geopackage_import_options()
		return {'FINISHED'}


classes = [
	IMPORTGIS_PG_layer_settings,
	IMPORTGIS_OT_geopackage_select,
	IMPORTGIS_OT_geopackage_layer,
	IMPORTGIS_OT_ifc_map_conversion,
	IMPORTGIS_OT_shapefile_file_dialog,
	IMPORTGIS_OT_shapefile_props_dialog,
	IMPORTGIS_OT_shapefile,
	IMPORTGIS_OT_shapefile_batch_file_dialog,
	IMPORTGIS_OT_shapefile_batch_props_dialog
]

def register():
	for cls in classes:
		try:
			bpy.utils.register_class(cls)
		except ValueError as e:
			log.warning('{} is already registered, now unregister and retry... '.format(cls))
			bpy.utils.unregister_class(cls)
			bpy.utils.register_class(cls)
	if bonsai_pset_display.install() is not None:
		bpy.app.timers.register(bonsai_pset_display.install, persistent=True)

def unregister():
	if bpy.app.timers.is_registered(bonsai_pset_display.install):
		bpy.app.timers.unregister(bonsai_pset_display.install)
	bonsai_pset_display.uninstall()
	for cls in classes:
		bpy.utils.unregister_class(cls)
