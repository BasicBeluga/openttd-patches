#!/usr/bin/env python3
"""Build 3D house models for the dashboard's 3D world view from the OpenGFX house sprites.

    python3 house_models.py OPENGFX_DIR [-o ../house_models.js] [--preview DIR]

OPENGFX_DIR is a checkout of https://github.com/OpenTTD/OpenGFX (GPL v2, like OpenTTD).

For every original house type (0..109), this reads from OpenTTD's src/table/town_land.h the sprite
each of its four colour variants draws when complete, with its 3D bounding box, finds that sprite in
the OpenGFX sheets, and turns it into a small textured model:

1. Shape: a box with a flat, gabled (ridge along x or y) or hipped roof, whose footprint, wall height
   and ridge height are chosen so its outline, drawn with the game's projection, best covers the
   sprite's opaque pixels.
2. Texture: every face of that shape that the game's camera sees is coloured by projecting it into
   the sprite, so its windows, doors and roof tiles land where the artist drew them. A face the
   camera does not see (the north-east and north-west walls) reuses the texture of the opposite face.
3. Ground: the house's ground sprite (pavement, grass, the stadium pitch) is unprojected onto the tile.

The result is one JavaScript file with a texture atlas (an 8-bit PNG) and the models' triangles.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ogfx  # noqa: E402

REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
VIEW = np.array([1.0, 1.0, 2.0]) / np.sqrt(6.0)  # towards the game's camera, in game units (x, y, z up)


def screen(p):
	"""OpenTTD's RemapCoords: game units to screen pixels at normal zoom."""
	x, y, z = p
	return ((y - x) * 2.0, x + y - z)


# ---------------------------------------------------------------- OpenTTD tables

def sprite_constants():
	consts = {}
	for path in ('src/table/sprites.h', 'src/slope_constants.h'):
		for name, val in re.findall(r'static (?:const|constexpr) (?:SpriteID|PaletteID|CursorID|uint|uint8_t|uint16_t|uint32_t)\s+(\w+)\s*=\s*([^;]+);', open(os.path.join(REPO, path)).read()):
			consts[name] = val.strip()

	cache = {}

	def value(name, depth=0):
		"""The constant's value: integers, other constants, + - * / and parentheses; None if not that."""
		if name in cache:
			return cache[name]
		v = consts.get(name)
		if v is None or depth > 200:
			return None
		v = re.sub(r'/\*.*?\*/|//.*', '', v)
		out = []
		for t in re.findall(r'0x[0-9A-Fa-f]+|\d+|\w+|[-+*/()]|\S', v):
			if t[0].isdigit():
				out.append(str(int(t, 0)))
			elif t in '+-*()':
				out.append(t)
			elif t == '/':
				out.append('//')
			elif re.fullmatch(r'\w+', t):
				n = value(t, depth + 1)
				if n is None:
					return None
				out.append(str(n))
			else:
				return None
		try:
			cache[name] = int(eval(' '.join(out), {'__builtins__': {}}))  # only numbers and operators here
		except (SyntaxError, ZeroDivisionError):
			cache[name] = None
		return cache[name]
	return {k: value(k) for k in consts}


def house_draw_data(consts):
	text = open(os.path.join(REPO, 'src/table/town_land.h')).read()
	body = text[text.index('_town_draw_tile_data[] = {'):]
	body = body[:body.index('};')]
	rows = []
	for m in re.finditer(r'^\s*M\(([^)]*)\)', body, re.M):
		f = [a.strip() for a in m.group(1).split(',')]

		def num(s):
			if s in ('PAL_NONE', '0'):
				return 0
			return int(s, 0) if s[0].isdigit() else consts[s]
		rows.append(dict(ground=num(f[0]), gpal=num(f[1]), sprite=num(f[2]), pal=num(f[3]),
			dx=int(f[4]), dy=int(f[5]), sx=int(f[6]), sy=int(f[7]), sz=int(f[8]), proc=int(f[9])))
	assert len(rows) == 110 * 16, len(rows)
	return rows


def house_climates():
	"""Climates (0 temperate, 1 arctic, 2 tropic, 3 toyland) each original house type can appear in."""
	text = open(os.path.join(REPO, 'src/table/town_land.h')).read()
	text = text[text.index('_original_house_specs[] = {'):]
	out, prev = [], {0}
	for m in re.finditer(r'MS\((.*?)\), // ([0-9A-Fa-f]+)', text, re.S):
		zones = m.group(1)
		c = set()
		if 'ClimateTemperate' in zones:
			c.add(0)
		if 'ClimateSubarctic' in zones:
			c.add(1)
		if 'ClimateSubtropic' in zones:
			c.add(2)
		if 'ClimateToyland' in zones:
			c.add(3)
		if not c:
			c = prev  # a later part of a multi-tile house: as its northern part
		out.append(c)
		prev = c
	assert len(out) == 110, len(out)
	return out


def game_palette():
	"""OpenTTD's DOS palette (src/table/palettes.h)."""
	text = open(os.path.join(REPO, 'src/table/palettes.h')).read()
	text = text[text.index('_palette = {'):]
	text = text[:text.index('};')]
	cols = [(0, 0, 0)] + [tuple(map(int, m)) for m in re.findall(r'M\(\s*(\d+),\s*(\d+),\s*(\d+)\)', text)]
	assert len(cols) >= 256, len(cols)
	return np.array(cols[:256], np.uint8)


def merged_palette(sheet):
	"""The OpenGFX sheets' palette, with the game's greys at 1-9, which the sheets mark with placeholder magenta."""
	pal = sheet.copy()
	pal[1:10] = game_palette()[1:10]
	return pal


# ---------------------------------------------------------------- sprites

class SpriteImages:
	def __init__(self, ogfx_dir, table):
		self.dir, self.table, self.sheets = ogfx_dir, table, {}

	def get(self, sid, pal):
		"""(indices HxW uint8, palette 256x3, sprite) for a sprite, recoloured; index 0 is transparent."""
		s = self.table.get(sid)
		if not isinstance(s, ogfx.Sprite):
			return None
		if s.file not in self.sheets:
			im = Image.open(os.path.join(self.dir, s.file))
			if im.mode != 'P':
				return None
			pal_bytes = im.getpalette()[:768]
			pal_arr = np.zeros((256, 3), np.uint8)
			pal_arr[:len(pal_bytes) // 3] = np.array(pal_bytes, np.uint8).reshape(-1, 3)
			self.sheets[s.file] = (np.array(im), pal_arr)
		sheet, pal_arr = self.sheets[s.file]
		idx = sheet[s.y:s.y + s.h, s.x:s.x + s.w].copy()
		if pal:
			rc = self.table.get(pal)
			if isinstance(rc, ogfx.Recolour):
				idx = np.array(rc.map, np.uint8)[idx]
		return idx, pal_arr, s


# ---------------------------------------------------------------- shapes

def shape(kind, x0, x1, y0, y1, e, r):
	"""Faces (lists of 3D points, counter-clockwise seen from outside) of a box from z=0 to e with a roof up to r."""
	B = [(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)]
	T = [(x0, y0, e), (x1, y0, e), (x1, y1, e), (x0, y1, e)]
	walls = [[B[1], B[2], T[2], T[1]],  # x = x1, facing +x (south-west)
		[B[2], B[3], T[3], T[2]],  # y = y1, facing +y (south-east)
		[B[3], B[0], T[0], T[3]],  # x = x0
		[B[0], B[1], T[1], T[0]]]  # y = y0
	xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
	if kind == 'flat' or r <= e:
		return walls + [[T[0], T[1], T[2], T[3]]]
	if kind == 'gx':  # ridge along x, at y = ym
		R0, R1 = (x0, ym, r), (x1, ym, r)
		return [walls[0][:2] + [T[2], R1, T[1]], walls[1], walls[2][:2] + [T[0], R0, T[3]], walls[3],
			[T[2], T[3], R0, R1], [T[0], T[1], R1, R0]]
	if kind == 'gy':  # ridge along y, at x = xm
		R0, R1 = (xm, y0, r), (xm, y1, r)
		return [walls[0], walls[1][:2] + [T[3], R1, T[2]], walls[2], walls[3][:2] + [T[1], R0, T[0]],
			[T[1], T[2], R1, R0], [T[3], T[0], R0, R1]]
	if kind == 'hip':  # hipped, ridge along the longer side
		h = min(x1 - x0, y1 - y0) / 2
		if x1 - x0 >= y1 - y0:
			R0, R1 = (x0 + h, ym, r), (x1 - h, ym, r)
			return walls + [[T[1], T[2], R1], [T[2], T[3], R0, R1], [T[3], T[0], R0], [T[0], T[1], R1, R0]]
		R0, R1 = (xm, y0 + h, r), (xm, y1 - h, r)
		return walls + [[T[1], T[2], R1, R0], [T[2], T[3], R1], [T[3], T[0], R0, R1], [T[0], T[1], R0]]
	raise ValueError(kind)


def silhouette(points, origin, w, h):
	im = Image.new('L', (w, h), 0)
	pts = [screen(p) for p in points]
	hull = convex_hull([(px - origin[0], py - origin[1]) for px, py in pts])
	ImageDraw.Draw(im).polygon(hull, fill=1)
	return np.array(im, bool)


def convex_hull(pts):
	pts = sorted(set(pts))
	if len(pts) < 3:
		return pts

	def cross(o, a, b):
		return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
	lower, upper = [], []
	for p in pts:
		while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
			lower.pop()
		lower.append(p)
	for p in reversed(pts):
		while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
			upper.pop()
		upper.append(p)
	return lower[:-1] + upper[:-1]


def fit_shape(mask, origin, row):
	"""The shape whose projected outline best matches the sprite's opaque pixels (by intersection over union)."""
	h, w = mask.shape
	area = mask.sum()
	if area == 0:
		return None
	cache = {}

	def score(params):
		if params in cache:
			return cache[params]
		kind, x0, x1, y0, y1, e, r = params
		if x1 - x0 < 1 or y1 - y0 < 1 or e < 1:
			return -1
		pts = [p for f in shape(kind, x0, x1, y0, y1, e, r) for p in f]
		sil = silhouette(pts, origin, w, h)
		inter = np.logical_and(sil, mask).sum()
		s = inter / (area + sil.sum() - inter)
		cache[params] = s
		return s

	x0, x1, y0, y1 = row['dx'], row['dx'] + row['sx'], row['dy'], row['dy'] + row['sy']
	x0, x1, y0, y1 = max(0, x0), min(16, x1), max(0, y0), min(16, y1)
	# The highest opaque pixel bounds how tall it can be: z of the top of the footprint's far corner.
	top = origin[1] + np.argmax(mask.any(axis=1))
	zmax = max(2, int(x0 + y0 - top) + 2)
	best = None
	for kind in ('flat', 'gx', 'gy', 'hip'):
		for e in range(1, zmax + 1, 2):
			for r in ([e] if kind == 'flat' else range(e + 2, zmax + 1, 2)):
				p = (kind, x0, x1, y0, y1, e, r)
				s = score(p)
				if best is None or s > best[0]:
					best = (s, p)
	# Refine by coordinate descent over every parameter, in steps of 1 unit.
	for _ in range(6):
		improved = False
		for k in range(1, 7):
			for d in (-1, 1):
				p = list(best[1])
				p[k] += d
				if k <= 4 and not (0 <= p[k] <= 16):
					continue
				if best[1][0] == 'flat' and k == 6:
					continue
				if best[1][0] == 'flat':
					p[6] = p[5]
				p = tuple(p)
				s = score(p)
				if s > best[0] + 1e-9:
					best, improved = (s, p), True
		if not improved:
			break
	return best


# ---------------------------------------------------------------- textures

class Atlas:
	"""Shelf-packed 8-bit texture atlas; each rectangle has a 1 texel border copied from its edge."""

	def __init__(self, width=1024):
		self.w, self.rows, self.x, self.y, self.row_h = width, [], 0, 0, 0
		self.img = np.zeros((4096, width), np.uint8)
		self.cache = {}

	def add(self, tex):
		key = hashlib.sha1(tex.tobytes() + bytes(tex.shape[:2])).digest()
		if key in self.cache:
			return self.cache[key]
		h, w = tex.shape
		pad = np.pad(tex, 1, mode='edge')
		if self.x + w + 2 > self.w:
			self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
		if self.y + h + 2 > self.img.shape[0]:
			self.img = np.concatenate([self.img, np.zeros_like(self.img)])
		self.img[self.y:self.y + h + 2, self.x:self.x + w + 2] = pad
		pos = (self.x + 1, self.y + 1)
		self.x += w + 2
		self.row_h = max(self.row_h, h + 2)
		self.cache[key] = pos
		return pos

	def png(self, palette):
		h = self.y + self.row_h
		h = 1 << max(0, (h - 1).bit_length())
		im = Image.fromarray(self.img[:h], 'P')
		im.putpalette(palette.flatten().tolist())
		buf = io.BytesIO()
		im.save(buf, 'PNG', optimize=True)
		return buf.getvalue(), self.w, h


def fill_holes(idx, fallback=0):
	"""Give transparent texels (index 0) the value of a near opaque one, or fallback if there is none."""
	if not (idx == 0).any():
		return idx
	if not (idx != 0).any():
		return np.full_like(idx, fallback)
	out = idx.copy()
	for _ in range(64):
		holes = out == 0
		if not holes.any():
			break
		for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
			src = np.roll(out, (dy, dx), axis=(0, 1))
			take = holes & (src != 0) & (out == 0)
			out[take] = src[take]
	return out


def face_texture(face, idx, origin):
	"""Sample the sprite over a planar face. Returns (texture, uv per vertex in texels, basis)."""
	P = np.array(face, float)
	a, b = P[1] - P[0], P[-1] - P[0]
	# Orthonormal basis on the face's plane: u along its first edge, v perpendicular to it within the plane.
	u = a / np.linalg.norm(a)
	n = np.cross(a, b)
	n /= np.linalg.norm(n)
	v = np.cross(n, u)
	coords = np.stack([(P - P[0]) @ u, (P - P[0]) @ v], axis=1)
	lo, hi = coords.min(axis=0), coords.max(axis=0)
	# Texel size from how many screen pixels a unit along u and along v covers (at least 1 texel a pixel).
	def px_per_unit(d):
		s0, s1 = np.array(screen(P[0])), np.array(screen(P[0] + d))
		return np.linalg.norm(s1 - s0)
	du, dv = max(1.0, px_per_unit(u)), max(1.0, px_per_unit(v))
	tw = max(1, int(np.ceil((hi[0] - lo[0]) * du)))
	th = max(1, int(np.ceil((hi[1] - lo[1]) * dv)))
	tu = lo[0] + (np.arange(tw) + 0.5) / tw * (hi[0] - lo[0])
	tv = lo[1] + (np.arange(th) + 0.5) / th * (hi[1] - lo[1])
	U, V = np.meshgrid(tu, tv)
	pts = P[0] + U[..., None] * u + V[..., None] * v
	sx = (pts[..., 1] - pts[..., 0]) * 2.0 - origin[0]
	sy = pts[..., 0] + pts[..., 1] - pts[..., 2] - origin[1]
	ix, iy = np.floor(sx).astype(int), np.floor(sy).astype(int)
	ok = (ix >= 0) & (iy >= 0) & (ix < idx.shape[1]) & (iy < idx.shape[0])
	tex = np.zeros((th, tw), np.uint8)
	tex[ok] = idx[iy[ok], ix[ok]]
	# The v axis runs up the face; store the texture with its top row first.
	tex = tex[::-1]
	uv = np.stack([(coords[:, 0] - lo[0]) / (hi[0] - lo[0]) * tw, th - (coords[:, 1] - lo[1]) / (hi[1] - lo[1]) * th], axis=1)
	return tex, uv


def mirror_of(face, box):
	"""The face this one mirrors: the same face reflected through the footprint's centre on x or y."""
	x0, x1, y0, y1 = box
	P = np.array(face, float)
	n = np.cross(P[1] - P[0], P[-1] - P[0])
	if abs(n[0]) >= abs(n[1]):
		return [(x0 + x1 - p[0], p[1], p[2]) for p in face], 'x'
	return [(p[0], y0 + y1 - p[1], p[2]) for p in face], 'y'


def build_model(row, images, atlas):
	"""Triangles [x, y, z, u, v, light] (game units, atlas texels) for one variant of a house."""
	tris = []
	info = {}
	roof = []  # (texture, palette, weight) of the faces seen from above, for the model's colour from afar
	# Ground: the ground sprite unprojected onto the flat tile, from (0, 0) to (16, 16) at z = 0.
	g = images.get(row['ground'], row['gpal']) if row['ground'] else None
	if g is not None:
		gidx, gpal, gs = g
		face = [(0, 0, 0), (16, 0, 0), (16, 16, 0), (0, 16, 0)]
		tex, uv = face_texture(face, gidx, (gs.xoff, gs.yoff))
		tex = fill_holes(tex)
		roof.append((tex, None, 256.0))
		ox, oy = atlas.add(tex)
		quad = [(*face[k], ox + uv[k][0], oy + uv[k][1], 1.0) for k in range(4)]
		tris += [quad[0], quad[1], quad[2], quad[0], quad[2], quad[3]]
	b = images.get(row['sprite'], row['pal']) if row['sprite'] else None
	if b is None:
		return tris, info, roof
	idx, pal, s = b
	opaque = idx[idx != 0]
	common = int(np.bincount(opaque).argmax()) if opaque.size else 0
	sx, sy = screen((row['dx'], row['dy'], 0))
	origin = (sx + s.xoff, sy + s.yoff)
	fit = fit_shape(idx != 0, origin, row)
	if fit is None:
		return tris, info, roof
	roof.clear()
	score, (kind, x0, x1, y0, y1, e, r) = fit
	info = dict(kind=kind, box=(x0, x1, y0, y1), e=e, r=r, iou=round(float(score), 3))
	faces = shape(kind, x0, x1, y0, y1, e, r)
	placed = {}
	for face in faces:
		P = np.array(face, float)
		n = np.cross(P[1] - P[0], P[-1] - P[0])
		n /= np.linalg.norm(n)
		seen = n @ VIEW
		light = 1.0
		src = face
		if seen < 0.25:
			src, _ = mirror_of(face, (x0, x1, y0, y1))
			light = 0.82
		key = tuple(map(tuple, np.round(src, 3)))
		if key not in placed:
			tex, uv = face_texture(src, idx, origin)
			tex = fill_holes(tex, common)
			ox, oy = atlas.add(tex)
			placed[key] = (ox, oy, uv)
			if n[2] > 0.3:
				roof.append((tex, None, polygon_area(face) * n[2]))
		ox, oy, uv = placed[key]
		verts = [(*face[k], ox + uv[k][0], oy + uv[k][1], light) for k in range(len(face))]
		for k in range(1, len(verts) - 1):
			tris += [verts[0], verts[k], verts[k + 1]]
	return tris, info, roof


def polygon_area(face):
	P = np.array(face, float)
	return float(np.linalg.norm(sum(np.cross(P[k] - P[0], P[k + 1] - P[0]) for k in range(1, len(P) - 1))) / 2)


def mean_colour(roof, pal):
	"""Mean colour of the faces seen from above, weighted by their area, as #rrggbb."""
	total, weight = np.zeros(3), 0.0
	for tex, _, w in roof:
		rgb = pal[tex.flatten()].astype(float)
		total += rgb.mean(axis=0) * w
		weight += w
	if not weight:
		return None
	return '#%02x%02x%02x' % tuple(int(round(c)) for c in total / weight)


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('ogfx', help='OpenGFX source checkout')
	ap.add_argument('-o', '--out', default=os.path.join(REPO, 'mqtt-test', 'house_models.js'))
	ap.add_argument('--preview', help='write the atlas and a fit report to this directory')
	args = ap.parse_args()

	consts = sprite_constants()
	rows = house_draw_data(consts)
	climates = house_climates()
	tables = ogfx.load_climates(args.ogfx, os.path.join(REPO, 'src/table/landscape_sprite.h'))
	atlas = Atlas()
	palette = None
	models, model_ids, colours, heights = [], {}, [], []
	table = [[None] * 110 for _ in range(4)]  # climate -> house -> [model per variant]
	report = []
	images_by_climate = {c: SpriteImages(args.ogfx, tables[c]) for c in range(4)}
	for house in range(110):
		for climate in sorted(climates[house]):
			images = images_by_climate[climate]
			variants = []
			for var in range(4):
				row = rows[house << 4 | var << 2 | 3]  # building stage 3: complete
				tris, info, roof = build_model(row, images, atlas)
				flat = [round(v * 2) / 2 if k < 3 else round(v, 2) for t in tris for k, v in enumerate(t)]
				key = json.dumps(flat)
				if key not in model_ids:
					model_ids[key] = len(models)
					models.append(flat)
					if palette is None and images.sheets:
						palette = merged_palette(next(iter(images.sheets.values()))[1])
					colours.append(mean_colour(roof, palette))
					heights.append(max([t[2] for t in tris] or [0]))
				variants.append(model_ids[key])
				report.append(dict(house=house, climate=climate, variant=var, sprite=row['sprite'], **info))
			table[climate][house] = variants
	png, aw, ah = atlas.png(palette)
	data = dict(
		source='OpenGFX (GPL v2), https://github.com/OpenTTD/OpenGFX; generated by mqtt-test/models/house_models.py',
		atlas=base64.b64encode(png).decode(), atlas_w=aw, atlas_h=ah,
		# Per model: triangles as [x, y, z, u, v, light] in game units (a tile is 16) and atlas texels.
		models=models,
		# Per model: the mean colour seen from above and the height in game units, for blocks seen from afar.
		colours=colours, heights=heights,
		# houses[climate][house type] = model index for each of the four colour variants (TileHash2Bit).
		houses=table,
	)
	with open(args.out, 'w') as f:
		f.write('/* 3D house models derived from OpenGFX house sprites. OpenGFX is GPL v2: https://github.com/OpenTTD/OpenGFX\n')
		f.write(' * Generated by mqtt-test/models/house_models.py; do not edit. */\n')
		f.write('window.HOUSE_MODELS = ')
		json.dump(data, f, separators=(',', ':'))
		f.write(';\n')
	print(f'{len(models)} models, atlas {aw}x{ah} ({len(png) // 1024} kB), {os.path.getsize(args.out) // 1024} kB in {args.out}')
	if args.preview:
		os.makedirs(args.preview, exist_ok=True)
		open(os.path.join(args.preview, 'atlas.png'), 'wb').write(png)
		json.dump(report, open(os.path.join(args.preview, 'fits.json'), 'w'), indent=1)


if __name__ == '__main__':
	main()
