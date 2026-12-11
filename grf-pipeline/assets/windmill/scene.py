"""A windmill and its barn on a 2x1 footprint, with sails that turn: the step 2 test asset.

Called by pipeline/render.py as build(bpy, spec). Tile units; the footprint is x 0..2, y 0..1 (+x is
the screen's bottom-left). The mill stands on the north tile, the barn on the south-west one. The sails face
+y (south-east) and turn about that axis: keyframed from 0 to 90 degrees over frames 1..9, which with
four sails is one whole cycle, so the sprite animation loops without a jump.
"""
import math


def material(bpy, name):
	return bpy.data.materials.get(name) or bpy.data.materials.new(name)


def box(bpy, centre, size, mat, bevel=0.006):
	bpy.ops.mesh.primitive_cube_add(size=1, location=centre)
	o = bpy.context.object
	o.scale = size
	bpy.ops.object.transform_apply(scale=True)
	if bevel:
		b = o.modifiers.new('bevel', 'BEVEL')
		b.width, b.segments = bevel, 1
	o.data.materials.append(mat)
	return o


def build(bpy, spec):
	body, cap, sail, frame = (material(bpy, n) for n in ('MillBody', 'MillCap', 'Sail', 'SailFrame'))
	brick, tiles = material(bpy, 'Brick'), material(bpy, 'RoofTiles')

	# Mill: a tapered octagonal tower and a cap.
	cx, cy = 0.5, 0.5
	bpy.ops.mesh.primitive_cone_add(vertices=8, radius1=0.22, radius2=0.14, depth=0.56, location=(cx, cy, 0.28))
	tower = bpy.context.object
	tower.rotation_euler = (0, 0, math.radians(22.5))
	tower.data.materials.append(body)
	bpy.ops.mesh.primitive_cone_add(vertices=8, radius1=0.17, radius2=0.03, depth=0.16, location=(cx, cy, 0.64))
	bpy.context.object.data.materials.append(cap)
	# Door and a band of small windows, so the tower reads at 1x.
	box(bpy, (cx + 0.06, cy + 0.17, 0.06), (0.07, 0.03, 0.11), frame, 0)

	# Sails on a hub in front of the cap, facing +y.
	hub_z = 0.6
	bpy.ops.object.empty_add(location=(cx, cy + 0.2, hub_z))
	hub = bpy.context.object
	hub.name = 'SailHub'
	box(bpy, (cx, cy + 0.12, hub_z), (0.035, 0.18, 0.035), frame, 0).parent = None
	for k in range(4):
		arm = bpy.data.objects.new(f'arm{k}', None)
		bpy.context.scene.collection.objects.link(arm)
		arm.parent = hub
		arm.rotation_euler = (0, math.radians(90 * k), 0)
		spar = box(bpy, (0, 0, 0.19), (0.018, 0.012, 0.38), frame, 0)
		cloth = box(bpy, (0.045, 0.004, 0.22), (0.075, 0.006, 0.28), sail, 0)
		for o in (spar, cloth):
			o.parent = arm
	hub.rotation_mode = 'XYZ'
	for frame_no, angle in ((1, 0.0), (9, 90.0)):
		hub.rotation_euler = (0, math.radians(angle), 0)
		hub.keyframe_insert('rotation_euler', index=1, frame=frame_no)
	for fc in hub.animation_data.action.fcurves:
		for kp in fc.keyframe_points:
			kp.interpolation = 'LINEAR'
	bpy.context.scene.frame_start, bpy.context.scene.frame_end = 1, 8

	# Barn on the next tile to the south-west: brick walls and a tiled gable roof.
	bx, by = 1.5, 0.5
	box(bpy, (bx, by, 0.1), (0.56, 0.44, 0.2), brick)
	bpy.ops.mesh.primitive_cone_add(vertices=3, radius1=0.33, depth=0.6, location=(bx, by, 0.27))
	roof = bpy.context.object
	roof.rotation_euler = (math.radians(90), math.radians(90), 0)   # a prism along x, ridge on top
	roof.scale = (0.48, 1.0, 1.0)
	roof.data.materials.append(tiles)
	box(bpy, (bx - 0.29, by - 0.05, 0.07), (0.02, 0.12, 0.14), frame, 0)   # door, south-west end
