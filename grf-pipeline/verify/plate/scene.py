"""A flat 1x1 plate at ground level, exactly covering the tile: the alignment test renders it."""


def build(bpy, spec):
	bpy.ops.mesh.primitive_plane_add(size=1, location=(0.5, 0.5, 0))
	o = bpy.context.object
	mat = bpy.data.materials.new('Plate')
	o.data.materials.append(mat)
