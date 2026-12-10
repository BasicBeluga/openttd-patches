"""Suzanne on a stone plinth, built in Blender (Suzanne is Blender's built-in test mesh).

Called by pipeline/render.py as build(bpy, spec). Tile units: the tile is [0,1]x[0,1], z up; +x is
the screen's bottom-left (south-west). Suzanne faces +x in view 0, so the four views show her from
three-quarters front-left, front-right, and the two back three-quarters.
"""
import math


def material(bpy, name):
	return bpy.data.materials.get(name) or bpy.data.materials.new(name)


def build(bpy, spec):
	stone = material(bpy, 'Stone')
	statue = material(bpy, 'Statue')

	# Two-step plinth, bevelled so its edges catch light like drawn masonry does.
	z = 0.0
	for size, height in [(0.62, 0.05), (0.44, 0.13)]:
		bpy.ops.mesh.primitive_cube_add(size=1, location=(0.5, 0.5, z + height / 2))
		o = bpy.context.object
		o.scale = (size, size, height)
		bpy.ops.object.transform_apply(scale=True)
		bev = o.modifiers.new('bevel', 'BEVEL')
		bev.width, bev.segments = 0.012, 2
		o.data.materials.append(stone)
		z += height

	bpy.ops.mesh.primitive_monkey_add(size=2, location=(0, 0, 0))
	head = bpy.context.object
	head.rotation_euler = (0, 0, math.radians(90))      # her face (-Y) turned to +x
	scale = 0.24
	head.scale = (scale,) * 3
	head.location = (0.5, 0.5, z + 0.98 * scale - 0.03)  # chin resting on the plinth
	sub = head.modifiers.new('subd', 'SUBSURF')
	sub.levels = sub.render_levels = 2
	for p in head.data.polygons:
		p.use_smooth = True
	head.data.materials.append(statue)
