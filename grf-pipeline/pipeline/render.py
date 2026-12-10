"""Blender stage: render an asset's views the way the game projects them.

Run inside Blender:  blender -b --factory-startup --python render.py -- <asset.json> <out dir>

World units: 1 Blender unit = 1 tile (16 game units). The game's axes are kept as they are: +x runs to
the bottom-left of the screen (south-west), +y to the bottom-right (south-east), +z up; a tile's north
corner is the origin and it covers [0,1]x[0,1]. The game draws a world point at

	screen x = 32 * (y - x)            pixels, at normal zoom
	screen y = 16 * (x + y) - ZPX * z

which is an orthographic camera at 30 degrees elevation looking north, with ZPX = 32*sqrt(1.5) = 39.19
pixels for one tile of height. That camera is built here, and checked against the formula above.

For each view the asset is turned by 90 degrees about its footprint centre (camera and sun stay put,
as they do in game), and these are written at RENDER_ZOOM times normal size:
	view<N>_beauty.png  shaded RGBA
	view<N>_albedo.png  each surface's own colour, unlit (textures included), to pick palette ramps by
	view<N>_id.png      each pixel's material, as a flat colour (see ID_COLOURS)
	view<N>_shadow.png  (if the asset has ground_shadow) the shadow the asset casts on flat ground, as alpha
plus meta.json describing where the tile's north corner landed in them.
"""

import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector
from bpy_extras.object_utils import world_to_camera_view

RENDER_ZOOM = 4                       # render at the game's 4x zoom; smaller zooms are made from it
ZPX = 32 * math.sqrt(1.5)             # pixels per tile of height, at normal zoom
ID_COLOURS = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 1.0, 0.0), (1.0, 0.0, 1.0),
	(0.0, 1.0, 1.0), (1.0, 0.5, 0.0), (0.5, 0.0, 1.0), (0.0, 0.5, 0.0), (0.5, 0.5, 1.0)]


def screen_px(p, north, zoom):
	"""The formula the game uses, in image pixels (continuous), for a world point p."""
	x, y, z = p
	return (north[0] + zoom * 32 * (y - x), north[1] + zoom * (16 * (x + y) - ZPX * z))


def setup_scene():
	bpy.ops.wm.read_factory_settings(use_empty=True)
	scene = bpy.context.scene
	scene.render.engine = 'CYCLES'
	scene.cycles.device = 'CPU'
	scene.cycles.use_denoising = False
	scene.render.film_transparent = True
	scene.render.image_settings.file_format = 'PNG'
	scene.render.image_settings.color_mode = 'RGBA'
	scene.view_settings.view_transform = 'Standard'
	scene.view_settings.look = 'None'
	return scene


def mesh_points(objs):
	"""World-space vertices of every mesh in objs and their children."""
	pts = []
	stack = list(objs)
	while stack:
		o = stack.pop()
		stack.extend(o.children)
		if o.type == 'MESH':
			mw = o.matrix_world
			pts.extend(mw @ v.co for v in o.data.vertices)
	return pts


def fit_model(roots, fit, footprint):
	"""Turn, scale and move imported geometry into the footprint: an empty parent does it, so the
	model's own node hierarchy (and any animation in it) is left as it was.

	fit: rotate_z (degrees), then height (tiles, for the whole model) or scale (tiles per model unit);
	the result's bounding box is centred on the footprint and stood on z = 0."""
	holder = bpy.data.objects.new('fit', None)
	bpy.context.scene.collection.objects.link(holder)
	for o in roots:
		mw = o.matrix_world.copy()
		o.parent = holder
		o.matrix_world = mw
	bpy.context.view_layer.update()
	rot = Matrix.Rotation(math.radians(fit.get('rotate_z', 0)), 4, 'Z')
	pts = [rot @ p for p in mesh_points([holder])]
	lo = Vector([min(p[i] for p in pts) for i in range(3)])
	hi = Vector([max(p[i] for p in pts) for i in range(3)])
	if 'height' in fit:
		s = fit['height'] / (hi.z - lo.z)
	else:
		s = fit.get('scale', 1.0)
	centre = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z)) * s
	move = Vector((footprint[0] / 2, footprint[1] / 2, 0)) - centre
	holder.matrix_world = Matrix.Translation(move) @ Matrix.Scale(s, 4) @ rot
	bpy.context.view_layer.update()
	size = (hi - lo) * s
	print(f'fit: scale {s:.5f}, size {size.x:.3f} x {size.y:.3f} x {size.z:.3f} tiles')
	if size.x > footprint[0] + 1e-3 or size.y > footprint[1] + 1e-3:
		print(f'warning: the model ({size.x:.2f} x {size.y:.2f}) overhangs its footprint {footprint}')
	return [holder]


def load_model(spec, base):
	"""Build or import the asset's geometry into the scene; return its top-level objects."""
	before = set(bpy.data.objects)
	model = spec['model']
	if 'scene_script' in model:
		ns = {'__name__': 'asset_scene', '__file__': os.path.join(base, model['scene_script'])}
		with open(ns['__file__']) as f:
			exec(compile(f.read(), ns['__file__'], 'exec'), ns)
		ns['build'](bpy, spec)
	elif 'file' in model:
		path = os.path.join(base, model['file'])
		ext = os.path.splitext(path)[1].lower()
		if ext in ('.glb', '.gltf'):
			bpy.ops.import_scene.gltf(filepath=path)
		elif ext == '.obj':
			bpy.ops.wm.obj_import(filepath=path, forward_axis='Y', up_axis='Z')
		elif ext == '.blend':
			with bpy.data.libraries.load(path) as (src, dst):
				dst.objects = list(src.objects)
			for o in dst.objects:
				if o is not None and o.type in ('MESH', 'EMPTY', 'CURVE'):
					bpy.context.scene.collection.objects.link(o)
		else:
			raise SystemExit(f'cannot import {path}')
		# Importers leave lights and cameras of their own; this stage brings its own.
		for o in [o for o in bpy.data.objects if o not in before and o.type in ('LIGHT', 'CAMERA')]:
			bpy.data.objects.remove(o)
	else:
		raise SystemExit('model needs scene_script or file')
	new = [o for o in bpy.data.objects if o not in before]
	roots = [o for o in new if o.parent is None or o.parent not in new]
	if 'fit' in model:
		roots = fit_model(roots, model['fit'], spec.get('footprint', [1, 1]))
	return roots


def make_camera(scene, width, height, north, zoom):
	"""An orthographic camera that draws the world as the game does, onto a width x height image."""
	s = zoom * 32 * math.sqrt(2)      # pixels per Blender unit, on the image plane
	scene.render.resolution_x, scene.render.resolution_y = width, height
	scene.render.resolution_percentage = 100
	cam = bpy.data.cameras.new('ottd_cam')
	cam.type = 'ORTHO'
	cam.ortho_scale = max(width, height) / s
	cam.sensor_fit = 'AUTO'
	cam.clip_start, cam.clip_end = 0.1, 200
	obj = bpy.data.objects.new('ottd_cam', cam)
	scene.collection.objects.link(obj)
	scene.camera = obj
	obj.rotation_euler = (math.radians(60), 0, math.radians(135))
	# Put the image centre on the ground point that the game's formula sends there.
	du = (width / 2 - north[0]) / zoom / 32           # = y - x
	dv = (height / 2 - north[1]) / zoom / 16          # = x + y
	centre = Vector(((dv - du) / 2, (dv + du) / 2, 0))
	view_dir = obj.rotation_euler.to_matrix() @ Vector((0, 0, -1))
	obj.location = centre - view_dir * 50
	bpy.context.view_layer.update()
	# Check Blender agrees with the game's formula.
	for p in [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0.5, 0.5, 1), (0.2, 0.7, 0.4)]:
		v = world_to_camera_view(scene, obj, Vector(p))
		got = (v.x * width, (1 - v.y) * height)
		want = screen_px(p, north, zoom)
		if abs(got[0] - want[0]) > 0.01 or abs(got[1] - want[1]) > 0.01:
			raise SystemExit(f'camera disagrees with the game at {p}: {got} vs {want}')
	return obj


def make_lights(scene, light):
	"""A sun from the right of the screen (as OpenGFX is lit), and an even sky fill so shade is never black."""
	az = math.radians(light['sun_azimuth'])
	el = math.radians(light['sun_elevation'])
	# Azimuth is measured on screen: 0 = from the right edge of the screen (the east corner, direction
	# (-1, +1) in game axes), positive = swung towards the viewer.
	east, toward_viewer = Vector((-1, 1, 0)).normalized(), Vector((1, 1, 0)).normalized()
	horiz = east * math.cos(az) + toward_viewer * math.sin(az)
	to_sun = horiz * math.cos(el) + Vector((0, 0, math.sin(el)))
	sun = bpy.data.lights.new('sun', 'SUN')
	sun.energy = light['sun_strength']
	sun.angle = math.radians(light.get('sun_softness_deg', 2.0))
	sobj = bpy.data.objects.new('sun', sun)
	scene.collection.objects.link(sobj)
	sobj.rotation_euler = (-to_sun).to_track_quat('-Z', 'Y').to_euler()
	world = bpy.data.worlds.new('sky')
	world.use_nodes = True
	bg = world.node_tree.nodes['Background']
	bg.inputs['Color'].default_value = (*light.get('sky_colour', (1, 1, 1)), 1)
	bg.inputs['Strength'].default_value = light['sky_strength']
	scene.world = world
	return sobj


def principled(mat):
	if not mat.use_nodes:
		return None
	return next((n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)


def apply_materials(spec):
	"""Give each material in the spec its settings; return {material name: id slot}.

	A material with a colour gets it as a flat base colour; one without keeps what the model gave it
	(an imported model's textures). emission: false turns off glow, e.g. a lamp's lit glass."""
	slots = {}
	for i, (name, m) in enumerate(spec['materials'].items()):
		mat = bpy.data.materials.get(name)
		if mat is None:
			print(f'warning: material {name} is not used by the model')
			continue
		slots[name] = i
		if 'colour' in m:
			mat.use_nodes = True
		bsdf = principled(mat)
		if bsdf is None:
			continue
		if 'colour' in m:
			for link in list(bsdf.inputs['Base Color'].links):
				mat.node_tree.links.remove(link)
			bsdf.inputs['Base Color'].default_value = (*m['colour'], 1)
		if 'roughness' in m:
			bsdf.inputs['Roughness'].default_value = m['roughness']
		if 'metallic' in m:
			bsdf.inputs['Metallic'].default_value = m['metallic']
		if m.get('emission', True) is False:
			for name_ in ('Emission Strength',):
				if name_ in bsdf.inputs:
					bsdf.inputs[name_].default_value = 0.0
	for mat in bpy.data.materials:
		if mat.users and mat.name not in slots:
			print(f'warning: material {mat.name} has no entry in the spec; it will be matched to the nearest colours')
	return slots


def flat_materials(colour_of):
	"""Swap every used material for an emission shader; colour_of(mat, nodes, links) returns the socket or
	colour to emit."""
	for mat in bpy.data.materials:
		if not mat.users:
			continue
		was = principled(mat)
		source = None
		if was is not None:
			src = was.inputs['Base Color']
			source = src.links[0].from_socket if src.links else tuple(src.default_value)
		mat.use_nodes = True
		nt = mat.node_tree
		for n in [n for n in nt.nodes if n.type in ('OUTPUT_MATERIAL', 'BSDF_PRINCIPLED')]:
			nt.nodes.remove(n)
		em = nt.nodes.new('ShaderNodeEmission')
		out = nt.nodes.new('ShaderNodeOutputMaterial')
		nt.links.new(em.outputs[0], out.inputs[0])
		c = colour_of(mat, source)
		if isinstance(c, tuple):
			em.inputs['Color'].default_value = (*c[:3], 1)
		else:
			nt.links.new(c, em.inputs['Color'])


def flat_render_settings(scene):
	scene.world = None
	scene.view_settings.view_transform = 'Standard'
	scene.cycles.max_bounces = 0


def main():
	argv = sys.argv[sys.argv.index('--') + 1:]
	spec_path, out = argv[0], argv[1]
	spec = json.load(open(spec_path))
	base = os.path.dirname(os.path.abspath(spec_path))
	os.makedirs(out, exist_ok=True)
	scene = setup_scene()
	roots = load_model(spec, base)
	slots = apply_materials(spec)
	sun = make_lights(scene, spec['lighting'])
	scene.cycles.samples = spec.get('samples', 64)

	fx, fy = spec.get('footprint', [1, 1])
	hmax = spec['max_height']                       # tiles
	pivot = bpy.data.objects.new('pivot', None)
	scene.collection.objects.link(pivot)
	for o in roots:
		o.parent = pivot
	z = RENDER_ZOOM
	cal = spec.get('offset_calibration', [0, 0])
	views = []
	for v in range(spec.get('views', 4)):
		vx, vy = (fx, fy) if v % 2 == 0 else (fy, fx)
		top = math.ceil(ZPX * hmax) + 4             # room above the north corner, normal-zoom pixels
		side = 32 if spec.get('ground_shadow') else 0  # room each side for a shadow that leaves the tile
		w1, h1 = 32 * (vx + vy) + 2 * side, top + 16 * (vx + vy) + 2 + side
		# 'north' is where the tile's north corner is in the image, for sprite offsets; the camera puts it
		# offset_calibration (normal-zoom pixels, fractions allowed) further on, because the game's pixel
		# grid has the corner there: its flat tile is 64x31 pixels, not the 62x32 an exact projection gives.
		north = [(32 * vx + side) * z, top * z]
		views.append({'view': v, 'footprint': [vx, vy], 'size': [w1 * z, h1 * z], 'north': north,
			'camera_north': [north[0] + cal[0] * z, north[1] + cal[1] * z]})

	def render_views(suffix):
		cam = None
		for vi in views:
			v = vi['view']
			vx, vy = vi['footprint']
			# Turn about the footprint centre; the turned footprint starts at the origin again.
			pivot.matrix_world = Matrix.Translation((vx / 2, vy / 2, 0)) @ Matrix.Rotation(math.radians(90 * v), 4, 'Z') @ Matrix.Translation((-fx / 2, -fy / 2, 0))
			if cam is not None:
				bpy.data.objects.remove(cam)
			cam = make_camera(scene, vi['size'][0], vi['size'][1], vi['camera_north'], z)
			vi[suffix] = f'view{v}_{suffix}.png'
			scene.render.filepath = os.path.join(out, vi[suffix])
			bpy.ops.render.render(write_still=True)
		bpy.data.objects.remove(cam)

	render_views('beauty')

	shadow = spec.get('ground_shadow')
	if shadow:
		# The asset's shadow on flat ground, alone: a shadow catcher under it, the asset itself hidden
		# from the camera but still casting. Sky light off, so the shadow is the sun's.
		bpy.ops.mesh.primitive_plane_add(size=max(fx, fy) * 6, location=(fx / 2, fy / 2, 0))
		catcher = bpy.context.object
		catcher.is_shadow_catcher = True
		hidden = [o for o in bpy.data.objects if o.type == 'MESH' and o is not catcher]
		for o in hidden:
			o.visible_camera = False
		# Drawn sprites keep shadows short, so the shadow's sun stands higher than the shading sun.
		shadow_light = dict(spec['lighting'], sun_elevation=spec['shadow']['sun_elevation'])
		bpy.data.objects.remove(sun)
		sun = make_lights(scene, shadow_light)
		scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0.0
		render_views('shadow')
		bpy.data.objects.remove(catcher)
		for o in hidden:
			o.visible_camera = True

	# Albedo: every surface's own colour, unlit, textures included.
	flat_materials(lambda mat, source: source if source is not None else (0.5, 0.5, 0.5))
	flat_render_settings(scene)
	scene.cycles.samples = 16
	render_views('albedo')

	# Material id: flat colours, one sample per pixel and no blur between pixels.
	flat_materials(lambda mat, source: tuple(ID_COLOURS[slots[mat.name]]) if mat.name in slots else (1.0, 1.0, 1.0))
	scene.cycles.samples = 1
	scene.cycles.pixel_filter_type = 'BOX'
	scene.cycles.filter_width = 0.01
	scene.view_settings.view_transform = 'Raw'   # id colours written as they are, not display-encoded
	render_views('id')

	json.dump({'zoom': z, 'zpx': ZPX, 'views': views, 'id_colours': ID_COLOURS,
		'slots': slots}, open(os.path.join(out, 'meta.json'), 'w'), indent=1)
	print('RENDER_OK', out)


main()
