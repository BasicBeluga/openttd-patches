#!/usr/bin/env python3
"""Build 3D house models for the dashboard's 3D world view from the OpenGFX house sprites.

    python3 house_models.py OPENGFX_DIR [-o ../house_models.js] [--preview DIR]

OPENGFX_DIR is a checkout of https://github.com/OpenTTD/OpenGFX (GPL v2, like OpenTTD).

For every original house type (0..109), this reads from OpenTTD's src/table/town_land.h the sprite
each of its four colour variants draws when complete, with its 3D bounding box, finds that sprite in
the OpenGFX sheets, and turns it into a small textured model:

1. Shape: a box with a flat, gabled (ridge along x or y), hipped or truncated roof (a mansard, a flat
   top with pitched edges, or a pyramid or spire), whose footprint, wall height, ridge height and inset
   are chosen so its outline, drawn with the game's projection, best covers the sprite's opaque pixels.
   A sprite that is not one convex building (the stadium's stands, two tepees, a park's trees over its
   lawn, railings round a car park, a stepped tower) gets up to three such shapes, fitted together,
   when that covers it clearly better. A tall part that is mostly green is a tree: it stands
   on two crossed upright quads with its outline kept, as tile_models.py draws trees.
2. Texture: every face of that shape that the game's camera sees is coloured by projecting it into
   the sprite, so its windows, doors and roof tiles land where the artist drew them; with several
   shapes, only from the pixels where that face is in front. A face the camera does not see (the
   north-east and north-west walls) reuses the texture of the opposite face; so does a roof slope seen
   at a grazing angle, which has few pixels in the sprite, when the slope across the ridge has more.
3. Ground: the house's ground sprite (pavement, grass, the stadium pitch) is unprojected onto the tile.

--preview also writes gallery.html: every model next to its sprite, from the game's view and the other
three sides, worst fits first, to check the shapes by eye.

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

def shape(kind, x0, x1, y0, y1, e, r, i=0):
	"""Faces (lists of 3D points, counter-clockwise seen from outside) of a box from z=0 to e with a roof up to r.

	Roofs: flat; gabled with the ridge along x (gx) or y (gy); hipped; or truncated (trunc), four slopes up to a
	flat top inset i units from the walls: a mansard or a flat roof with a pitched edge, and a pyramid or spire
	once the inset reaches the middle."""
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
	if kind == 'trunc':
		ix, iy = min(i, (x1 - x0) / 2), min(i, (y1 - y0) / 2)
		U = [(x0 + ix, y0 + iy, r), (x1 - ix, y0 + iy, r), (x1 - ix, y1 - iy, r), (x0 + ix, y1 - iy, r)]
		faces = walls + [[T[1], T[2], U[2], U[1]], [T[2], T[3], U[3], U[2]], [T[3], T[0], U[0], U[3]],
			[T[0], T[1], U[1], U[0]], [U[0], U[1], U[2], U[3]]]
		return [f for f in (distinct(f) for f in faces) if len(f) >= 3]
	if kind == 'hip':  # hipped, ridge along the longer side
		h = min(x1 - x0, y1 - y0) / 2
		if x1 - x0 >= y1 - y0:
			R0, R1 = (x0 + h, ym, r), (x1 - h, ym, r)
			return walls + [[T[1], T[2], R1], [T[2], T[3], R0, R1], [T[3], T[0], R0], [T[0], T[1], R1, R0]]
		R0, R1 = (xm, y0 + h, r), (xm, y1 - h, r)
		return walls + [[T[1], T[2], R1, R0], [T[2], T[3], R1], [T[3], T[0], R0, R1], [T[0], T[1], R0]]
	raise ValueError(kind)


def distinct(face):
	"""The face without repeated corners, which a pointed truncated roof has."""
	out = []
	for q in face:
		if not out or q != out[-1]:
			out.append(q)
	if len(out) > 1 and out[0] == out[-1]:
		out.pop()
	return out


def believable(p):
	"""Whether a pitched roof is no steeper than a steep real one: else it is an A-frame tent or a leaning tower,
	which fits a tall sprite's outline but not its look. A pointed truncated roof (a spire) may be steeper."""
	kind, x0, x1, y0, y1, e, r, i = p
	rise = r - e
	if kind == 'flat' or rise <= 0:
		return True
	half = {'gx': (y1 - y0) / 2, 'gy': (x1 - x0) / 2}.get(kind, min(x1 - x0, y1 - y0) / 2)
	if kind != 'trunc':
		return rise <= ROOF_SLOPE * half
	inset = min(i, half)
	return inset > 0 and rise <= (SPIRE_SLOPE if i >= half else ROOF_SLOPE) * inset


ROOF_SLOPE = 3  # a roof rises at most this much for each unit it steps in from the walls
SPIRE_SLOPE = 12  # or this much, if it is a truncated roof that comes to a point
BASIC_ROOFS = ('flat', 'gx', 'gy', 'hip')
ROOFS = BASIC_ROOFS + ('trunc',)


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


def fit_shape(mask, origin, row, kinds=BASIC_ROOFS):
	"""The shape whose projected outline best matches the sprite's opaque pixels (by intersection over union),
	with one of the roofs in kinds."""
	h, w = mask.shape
	area = mask.sum()
	if area == 0:
		return None
	cache = {}

	def score(params):
		if params in cache:
			return cache[params]
		if params[1] >= params[2] or params[3] >= params[4] or params[5] < 1 or params[7] < 0:
			return -1
		if 'trunc' in kinds and not believable(params):  # houses; tile_models.py keeps its fits as they were
			return -1
		pts = [p for f in shape(*params) for p in f]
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
	for kind in kinds:
		for e in range(1, zmax + 1, 2):
			for r in ([e] if kind == 'flat' else range(e + 2, zmax + 1, 2)):
				for i in ((1, 2, 4, 8) if kind == 'trunc' else (0,)):
					p = (kind, x0, x1, y0, y1, e, r, i)
					s = score(p)
					if best is None or s > best[0]:
						best = (s, p)
	# Refine by coordinate descent over every parameter, in steps of 1 unit.
	for _ in range(6):
		improved = False
		for k in range(1, 8):
			for d in (-1, 1):
				p = list(best[1])
				p[k] += d
				if k <= 4 and not (0 <= p[k] <= 16):
					continue
				if k == 7 and (best[1][0] != 'trunc' or p[7] < 1):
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


def components(mask, min_area):
	"""Connected regions of a mask (8-connected), largest first, those of at least min_area pixels."""
	h, w = mask.shape
	label = np.where(mask, np.arange(1, h * w + 1).reshape(h, w), 0)
	while True:  # every pixel takes the largest label among its neighbours, until nothing changes
		p = np.pad(label, 1)
		nb = np.max([p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w] for dy in (-1, 0, 1) for dx in (-1, 0, 1)], axis=0)
		nb = np.where(mask, nb, 0)
		if (nb == label).all():
			break
		label = nb
	ids, counts = np.unique(label[mask], return_counts=True)
	order = np.argsort(-counts)
	return [label == ids[k] for k in order if counts[k] >= min_area]


class PartFit:
	"""Fits several shapes to one sprite, for sprites that are not one convex building: the stadium's stands,
	a park's trees over its pond, two tepees. Shapes are the ones fit_shape uses, scored together by how well
	the union of their outlines covers the sprite's opaque pixels."""

	def __init__(self, mask, origin, row, green=None, kinds=BASIC_ROOFS):
		self.mask, self.origin, self.area = mask, origin, mask.sum()
		self.kinds = kinds
		self.green = green  # pixels that are foliage-coloured: a thin part there is a tree, drawn on crossed quads
		self.h, self.w = mask.shape
		x0, x1, y0, y1 = row['dx'], row['dx'] + row['sx'], row['dy'], row['dy'] + row['sy']
		self.bounds = (max(0, x0), min(16, x1), max(0, y0), min(16, y1))
		top = origin[1] + np.argmax(mask.any(axis=1))
		self.zmax = max(2, int(self.bounds[0] + self.bounds[2] - top) + 2)
		self.sils = {}

	def sil(self, p):
		if p not in self.sils:
			_, x0, x1, y0, y1, e, r, _ = p
			if x1 - x0 < 1 or y1 - y0 < 1 or e < 1 or not believable(p):  # a roof no higher than the walls is flat, as in shape()
				self.sils[p] = None
			else:
				pts = [q for f in shape(*p) for q in f]
				self.sils[p] = silhouette(pts, self.origin, self.w, self.h)
		return self.sils[p]

	def score(self, parts):
		union = np.zeros_like(self.mask)
		for p in parts:
			s = self.sil(p)
			if s is None:
				return -1.0
			union |= s
		inter = np.logical_and(union, self.mask).sum()
		return inter / (self.area + union.sum() - inter)

	def starts(self, region, bases=(0,)):
		"""Shapes whose outline has the region's left, right and bottom screen extents. The region's bottom is
		at one of the heights in bases: on the ground, or on top of another part that hides the rest."""
		ys, xs = np.nonzero(region)
		sx, sy = xs + self.origin[0] + 0.5, ys + self.origin[1] + 0.5
		L, R, T = sx.min() / 2, sx.max() / 2, sy.min()
		bx0, bx1, by0, by1 = self.bounds
		out = []
		for base in sorted(set(bases)):
			B = sy.max() + base
			for x1 in range(bx0 + 1, bx1 + 1):
				# West corner (x1, y0) on the left, east corner (x0, y1) on the right, south corner (x1, y1) at the bottom.
				y0, y1 = int(round(L + x1)), int(round(B - x1))
				x0 = int(round(y1 - R))
				x0, y0, y1 = max(bx0, x0), max(by0, y0), min(by1, y1)
				if x1 - x0 < 2 or y1 - y0 < 2:
					continue
				e_top = max(1, int(round(x0 + y0 - T)))  # a flat roof's north corner on the top row
				out.append(('flat', x0, x1, y0, y1, e_top, e_top, 0))
				for kind in self.kinds[1:]:
					for e in range(1, e_top, 2):
						for i in ((1, 3, 8) if kind == 'trunc' else (0,)):
							out.append((kind, x0, x1, y0, y1, e, e_top + 1, i))
		return out

	def refine(self, parts, rounds=8, thin=2, max_e=None):
		"""Coordinate descent over every parameter of every part, and each part's roof kind. Parts stay at least
		thin units across: thinner, they are cards that only look right from the game's view."""
		parts = list(parts)
		best = self.score(parts)
		bx0, bx1, by0, by1 = self.bounds
		for _ in range(rounds):
			improved = False
			for i in range(len(parts)):
				cands = []
				for k in range(1, 8):
					for d in (-1, 1, -2, 2):
						p = list(parts[i])
						p[k] += d
						if k == 7 and (p[0] != 'trunc' or p[7] < 1):
							continue
						if p[0] == 'flat':
							if k == 6:
								continue
							p[6] = p[5]
						cands.append(p)
				for kind in self.kinds:
					if kind != parts[i][0]:
						p = list(parts[i])
						p[0] = kind
						p[6] = p[5] if kind == 'flat' else max(p[6], p[5] + 2)
						p[7] = 2 if kind == 'trunc' else 0
						cands.append(p)
				for p in cands:
					if not (bx0 <= p[1] <= p[2] - thin and p[2] <= bx1 and by0 <= p[3] <= p[4] - thin and p[4] <= by1 and 1 <= p[5] <= (max_e or self.zmax + 2) and p[6] <= (max_e or 999) + 4):
						continue
					trial = parts[:i] + [tuple(p)] + parts[i + 1:]
					if self.sil(trial[i]) is None or not self.plausible(trial, i):
						continue
					s = self.score(trial)
					if s > best + 1e-9:
						best, parts, improved = s, trial, True
			if not improved:
				break
		return best, parts

	def plausible(self, parts, i):
		"""Whether part i is a believable solid: the taller a part, the thicker it has to be, or else it is a
		card that only looks right from the game's view. Trees (mostly green) are exempt."""
		_, x0, x1, y0, y1, e, r, _ = parts[i]
		thick, tall = min(x1 - x0, y1 - y0), max(e, r)
		if thick >= (1 if tall <= WALL_HEIGHT else 2):
			return True
		return self.green is not None and tall >= FOLIAGE_HEIGHT and self.is_green(parts, i)

	def is_green(self, parts, i):
		"""Whether the pixels only part i covers are mostly foliage."""
		if len(parts) < 2:
			return False
		others = np.any([self.sil(p) for j, p in enumerate(parts) if j != i], axis=0)
		own = self.mask & self.sil(parts[i]) & ~others
		return own.sum() >= 20 and self.green[own].mean() > FOLIAGE_GREEN

	def add_part(self, parts):
		"""The parts with one more, placed on the largest region they leave uncovered, then all refined."""
		union = np.zeros_like(self.mask)
		for p in parts:
			union |= self.sil(p)
		regions = components(self.mask & ~union, max(12, self.area * 0.04))
		if not regions:
			return None
		starts = self.starts(regions[0], [0] + [p[5] for p in parts])
		if not starts:
			return None
		first = max(starts, key=lambda p: self.score(parts + [p]))
		return self.refine(parts + [first], thin=1)

	def regions(self, erode):
		"""The sprite's separate regions, once thin joins (railings, a white edge line) are cut by eroding it
		erode pixels; each region then takes back the pixels the erosion removed nearest to it."""
		m = self.mask
		for _ in range(erode):
			p = np.pad(m, 1)
			m = m & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
		regs = components(m, max(12, self.area * 0.04) / (1 + erode))
		for _ in range(erode + 1):
			for k, r in enumerate(regs):
				p = np.pad(r, 1)
				grown = r | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
				taken = np.any([q for j, q in enumerate(regs) if j != k], axis=0) if len(regs) > 1 else np.zeros_like(r)
				regs[k] = grown & self.mask & ~taken
		return regs

	def by_regions(self, n, erode=0):
		"""One part on each of the n largest separate regions of the sprite, then all refined together."""
		regions = self.regions(erode)[:n]
		if len(regions) < 2:
			return None
		parts = []
		for reg in regions:
			starts = self.starts(reg)
			if not starts:
				return None
			sub = PartFit(reg, self.origin, kinds=self.kinds, row=dict(dx=self.bounds[0], dy=self.bounds[2], sx=self.bounds[1] - self.bounds[0], sy=self.bounds[3] - self.bounds[2]))
			parts.append(sub.refine([max(starts, key=lambda p: sub.score([p]))])[1][0])
		return self.refine(parts)

	def greedy(self, parts, starts, n, thin=2, max_e=None):
		"""Add, one at a time, the start that most improves the union, up to n parts in all, then refine."""
		parts = list(parts)
		best = self.score(parts) if parts else 0.0
		while len(parts) < n:
			s, p = max(((self.score(parts + [p]), p) for p in starts), key=lambda c: c[0])
			if s <= best + PART_COST:
				break
			best, parts = s, parts + [p]
		return self.refine(parts, thin=thin, max_e=max_e) if parts else None

	def walls(self):
		"""Fences and railings: one-unit thick walls along the tile's edges, of any height."""
		bx0, bx1, by0, by1 = self.bounds
		starts = []
		for e in range(1, min(self.zmax, WALL_HEIGHT) + 1):
			starts += [('flat', bx0, bx0 + 1, by0, by1, e, e, 0), ('flat', bx1 - 1, bx1, by0, by1, e, e, 0),
				('flat', bx0, bx1, by0, by0 + 1, e, e, 0), ('flat', bx0, bx1, by1 - 1, by1, e, e, 0)]
		return self.greedy([], starts, MAX_PARTS, thin=1, max_e=WALL_HEIGHT)

	def on_slab(self):
		"""A low slab over the whole tile (a park's lawn and pond), with parts on the rest of the sprite."""
		bx0, bx1, by0, by1 = self.bounds
		slab = max((('flat', bx0, bx1, by0, by1, e, e, 0) for e in (1, 2, 3)), key=lambda p: self.score([p]))
		parts, r = [slab], None
		for _ in range(MAX_PARTS - 1):
			r = self.add_part(parts) or r
			if r is None or len(r[1]) == len(parts):
				break
			parts = r[1]
		return r

	def stacked(self, base):
		"""Stepped towers: the lower block of the single fit, at a few heights, with parts on what rises above it
		(a narrower tower, a spire). Each upper part stands on the ground inside the block, which hides its foot."""
		kind, x0, x1, y0, y1, e, r, i = base
		best = None
		for k in (1, 2, 3, 4):
			h = max(1, round(max(e, r) * k / 5))
			parts = [('flat', x0, x1, y0, y1, h, h, 0)]
			res = None
			for _ in range(MAX_PARTS - 1):
				res = self.add_part(parts) or res
				if res is None or len(res[1]) == len(parts):
					break
				parts = res[1]
			if res is not None and (best is None or res[0] > best[0]):
				best = res
		return best


WALL_HEIGHT = 12  # fences and railings are no taller than this, in game units
PART_COST = 0.08  # union overlap an extra part has to add to be worth it
MAX_PARTS = 3


def fit_parts(mask, origin, row, green=None, kinds=ROOFS):
	"""(overlap, [shape parameters]) for the sprite: one shape as fit_shape gives, or several if that fits it
	clearly better."""
	one = fit_shape(mask, origin, row, kinds)
	if one is None:
		return None
	pf = PartFit(mask, origin, row, green, kinds)
	cands = [(one[0], [one[1]])]
	parts = [one[1]]
	for _ in range(MAX_PARTS - 1):
		r = pf.add_part(parts)
		if r is None:
			break
		cands.append(r)
		parts = r[1]
	for r in (pf.walls(), pf.on_slab(), pf.stacked(one[1])):
		if r is not None:
			cands.append(r)
	for erode in (0, 1, 2):
		for n in range(2, MAX_PARTS + 1):
			r = pf.by_regions(n, erode)
			if r is not None:
				cands.append(r)
	cands = [c for c in cands if len(c[1]) == 1 or all(pf.plausible(c[1], i) for i in range(len(c[1])))]
	def cost(parts):  # a tree is cheap: it looks much better on crossed quads than painted on a box
		if len(parts) == 1:
			return 0.0
		trees = sum(1 for i, p in enumerate(parts) if max(p[5], p[6]) >= FOLIAGE_HEIGHT and pf.green is not None and pf.is_green(parts, i))
		return PART_COST * (len(parts) - 1 - trees) + PART_COST / 2 * trees
	best = max(cands, key=lambda c: c[0] - cost(c[1]))
	return best[0], best[1]


def depth_buffer(faces, origin, w, h):
	"""For each sprite pixel, the height of the front-most face drawn there (along the camera's ray the screen
	position fixes x and y from z, and a higher point is nearer the camera), or -inf where there is none."""
	zbuf = np.full((h, w), -np.inf)
	sx = np.arange(w)[None, :] + origin[0] + 0.5
	sy = np.arange(h)[:, None] + origin[1] + 0.5
	for face in faces:
		P = np.array(face, float)
		n = np.cross(P[1] - P[0], P[-1] - P[0])
		if n @ VIEW <= 1e-6:
			continue  # facing away
		im = Image.new('L', (w, h), 0)
		ImageDraw.Draw(im).polygon([(a - origin[0], b - origin[1]) for a, b in (screen(p) for p in face)], fill=1)
		inside = np.array(im, bool)
		# The ray through a pixel: (x0, y0, 0) + t (1, 1, 2), with (x0, y0) at z = 0; the face's plane gives t.
		x0 = (sy - sx / 2) / 2
		y0 = (sy + sx / 2) / 2
		t = (n @ P[0] - n[0] * x0 - n[1] * y0) / (n[0] + n[1] + 2 * n[2])
		zbuf = np.where(inside, np.maximum(zbuf, 2 * t), zbuf)
	return zbuf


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

	def png(self, palette, transparent=False):
		h = self.y + self.row_h
		h = 1 << max(0, (h - 1).bit_length())
		im = Image.fromarray(self.img[:h], 'P')
		im.putpalette(palette.flatten().tolist())
		buf = io.BytesIO()
		if transparent:  # index 0 transparent, as in the sprites: only trees keep it (other textures have their holes filled)
			im.save(buf, 'PNG', optimize=True, transparency=0)
		else:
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


def face_texture(face, idx, origin, zbuf=None):
	"""Sample the sprite over a planar face. Returns (texture, uv per vertex in texels). With a depth buffer,
	texels hidden behind another face are left transparent (index 0), for fill_holes to cover."""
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
	if zbuf is not None:
		ok[ok] &= pts[..., 2][ok] >= zbuf[iy[ok], ix[ok]] - 1.0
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


def build_model(row, images, atlas, multi=False):
	"""Triangles [x, y, z, u, v, light] (game units, atlas texels) for one variant of a house. With multi, a
	sprite that is not one convex building can be fitted with several shapes and trees on crossed quads, whose
	transparent texels (index 0) need an atlas that keeps index 0 transparent."""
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
	rgb = merged_palette(pal)[idx].astype(int)
	green = (idx != 0) & (rgb[..., 1] > rgb[..., 0] * 1.1) & (rgb[..., 1] > rgb[..., 2] * 1.1)
	fit = fit_parts(idx != 0, origin, row, green) if multi else fit_shape(idx != 0, origin, row)
	if fit is not None and not multi:
		fit = (fit[0], [fit[1]])
	if fit is None:
		return tris, info, roof
	roof.clear()
	score, parts = fit
	info = dict(parts=[dict(kind=k, box=(x0, x1, y0, y1), e=e, r=r, **({'inset': i} if k == 'trunc' else {}))
		for k, x0, x1, y0, y1, e, r, i in parts], iou=round(float(score), 3))
	if len(parts) == 1:
		info.update(info['parts'][0])
	trees = foliage_parts(parts, idx, pal, origin) if len(parts) > 1 else {}
	for i, own in trees.items():
		info['parts'][i]['kind'] = 'foliage'
		tris += foliage_quads(own, idx, origin, parts, i, atlas, roof)
	parts = [p for i, p in enumerate(parts) if i not in trees]
	shapes = [(p[1:5], shape(*p)) for p in parts]
	# With several parts, one can hide another: texture each face only from the pixels where it is in front.
	zbuf = depth_buffer([f for _, fs in shapes for f in fs], origin, idx.shape[1], idx.shape[0]) if len(parts) > 1 else None
	placed = {}
	for box, faces in shapes:
		for face in faces:
			P = np.array(face, float)
			n = np.cross(P[1] - P[0], P[-1] - P[0])
			n /= np.linalg.norm(n)
			seen = n @ VIEW
			light = 1.0
			src = face
			if seen < 0.25:
				src, _ = mirror_of(face, box)
				light = 0.82
			elif multi and n[2] > 0.3 and seen < GRAZING:
				# A roof slope seen at a grazing angle has few pixels in the sprite, and stretching them blurs
				# its tiles. Its mirror image across the building is usually the slope facing the camera: take
				# that one's texture, shaded to the slope's own mean brightness in the sprite.
				mirror, _ = mirror_of(face, box)
				M = np.array(mirror, float)
				m = np.cross(M[1] - M[0], M[-1] - M[0])
				better = -(m / np.linalg.norm(m)) @ VIEW  # a reflection reverses the corners' order
				if better >= seen * GRAZING_GAIN:
					own, _ = face_texture(face, idx, origin, zbuf)
					other, _ = face_texture(mirror, idx, origin, zbuf)
					light = shade_ratio(own, other, pal)
					src = mirror
			key = tuple(map(tuple, np.round(src, 3)))
			if key not in placed:
				tex, uv = face_texture(src, idx, origin, zbuf)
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


GRAZING = 0.6  # a roof slope seen less face-on than this (normal against the view, 1 face-on) is grazing
GRAZING_GAIN = 1.5  # and borrows its mirror's texture if that is seen this much more face-on


def shade_ratio(own, other, pal):
	"""The light that makes other's opaque texels as bright on average as own's, as the slope was drawn."""
	rgb = merged_palette(pal).astype(float) @ np.array([0.3, 0.59, 0.11])
	a, b = rgb[own[own != 0]], rgb[other[other != 0]]
	if not len(a) or not len(b) or b.mean() <= 0:
		return 0.82
	return float(np.clip(a.mean() / b.mean(), 0.7, 1.2))  # past these, stray pixels (edge lines) skew it


FOLIAGE_GREEN = 0.6  # share of green pixels that makes a tall part a tree, not a building
FOLIAGE_HEIGHT = 10  # game units: lower green parts (lawns, hedges) stay boxes


def green_share(pixels, pal):
	rgb = merged_palette(pal)[pixels].astype(int)
	if not len(rgb):
		return 0.0
	return float(((rgb[:, 1] > rgb[:, 0] * 1.1) & (rgb[:, 1] > rgb[:, 2] * 1.1)).mean())


def foliage_parts(parts, idx, pal, origin):
	"""{part index: its own pixels} for the parts that are trees: tall, and mostly green where no other part is."""
	h, w = idx.shape
	mask = idx != 0
	sils = [silhouette([q for f in shape(*p) for q in f], origin, w, h) for p in parts]
	out = {}
	for i, p in enumerate(parts):
		if max(p[5], p[6]) < FOLIAGE_HEIGHT:
			continue
		others = np.any([sl for j, sl in enumerate(sils) if j != i], axis=0)
		own = mask & sils[i] & ~others
		if own.sum() >= 20 and green_share(idx[own], pal) > FOLIAGE_GREEN:
			out[i] = own
	if len(out) == len(parts):
		return {}  # keep something solid under the trees
	return out


def foliage_quads(own, idx, origin, parts, i, atlas, roof):
	"""A tree as two crossed upright quads, as tile_models.py draws trees, showing the pixels it owns with the
	rest transparent. Its foot is the bottom middle of those pixels, on top of the part it stands on."""
	ys, xs = np.nonzero(own)
	r0, r1, c0, c1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
	tex = np.where(own[r0:r1, c0:c1], idx[r0:r1, c0:c1], 0).astype(np.uint8)
	fx = origin[0] + (c0 + c1) / 2  # foot, in screen pixels
	fy = origin[1] + r1
	z = 0.0
	for j, p in enumerate(parts):  # standing on the highest other part whose top is under the foot
		if j == i:
			continue
		_, x0, x1, y0, y1, e, _, _ = p
		gx, gy = (fy + e - fx / 2) / 2, (fy + e + fx / 2) / 2
		if x0 <= gx <= x1 and y0 <= gy <= y1:
			z = max(z, float(e))
	gx, gy = (fy + z - fx / 2) / 2, (fy + z + fx / 2) / 2
	gx, gy = min(15.0, max(1.0, gx)), min(15.0, max(1.0, gy))
	ox, oy = atlas.add(tex)
	th, tw = tex.shape
	roof.append((tex[tex != 0], None, float(own.sum()) / 4))
	tris = []
	half = tw / 2
	for k, (ax, ay) in enumerate(((-0.25, 0.25), (0.25, 0.25))):
		light = 1.0 if k == 0 else 0.88
		P = [(gx - half * ax, gy - half * ay, z), (gx + half * ax, gy + half * ay, z),
			(gx + half * ax, gy + half * ay, z + th), (gx - half * ax, gy - half * ay, z + th)]
		UV = [(ox, oy + th), (ox + tw, oy + th), (ox + tw, oy), (ox, oy)]
		V = [(*P[n], *UV[n], light) for n in range(4)]
		tris += [V[0], V[1], V[2], V[0], V[2], V[3]]
	return tris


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


# ---------------------------------------------------------------- gallery

def render(tris, atlas_rgb, turn=0, scale=2, atlas_idx=None):
	"""The model drawn as the game would, turned by turn quarter turns about the tile's centre: a small
	z-buffered rasteriser with nearest-texel sampling. Returns an RGB image (dark grey background)."""
	if not tris:
		return np.full((8, 8, 3), 40, np.uint8)
	T = np.array(tris, float)
	x, y = T[:, 0] - 8, T[:, 1] - 8
	for _ in range(turn % 4):
		x, y = -y, x
	X = ((y - x) * 2.0) * scale
	Y = (x + y - T[:, 2]) * scale
	D = x + y + 2 * T[:, 2]  # along the ray towards the camera: larger is nearer
	ox, oy = np.floor(X.min()) - 2, np.floor(Y.min()) - 2
	X, Y = X - ox, Y - oy
	w, h = int(np.ceil(X.max())) + 3, int(np.ceil(Y.max())) + 3
	img = np.full((h, w, 3), 40, np.uint8)
	zb = np.full((h, w), -np.inf)
	for k in range(0, len(T), 3):
		px, py, pd = X[k:k + 3], Y[k:k + 3], D[k:k + 3]
		uv, light = T[k:k + 3, 3:5], T[k, 5]
		area = (px[1] - px[0]) * (py[2] - py[0]) - (px[2] - px[0]) * (py[1] - py[0])
		if abs(area) < 1e-9:
			continue
		x0, x1 = int(np.floor(px.min())), int(np.ceil(px.max()))
		y0, y1 = int(np.floor(py.min())), int(np.ceil(py.max()))
		gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
		w0 = ((px[1] - gx) * (py[2] - gy) - (px[2] - gx) * (py[1] - gy)) / area
		w1 = ((px[2] - gx) * (py[0] - gy) - (px[0] - gx) * (py[2] - gy)) / area
		w2 = 1 - w0 - w1
		inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
		if not inside.any():
			continue
		d = w0 * pd[0] + w1 * pd[1] + w2 * pd[2]
		yy, xx = gy[inside].astype(int), gx[inside].astype(int)
		d = d[inside]
		front = d > zb[yy, xx] + 1e-6
		yy, xx, d = yy[front], xx[front], d[front]
		u = w0[inside][front] * uv[0, 0] + w1[inside][front] * uv[1, 0] + w2[inside][front] * uv[2, 0]
		v = w0[inside][front] * uv[0, 1] + w1[inside][front] * uv[1, 1] + w2[inside][front] * uv[2, 1]
		tu = np.clip(np.floor(u).astype(int), 0, atlas_rgb.shape[1] - 1)
		tv = np.clip(np.floor(v).astype(int), 0, atlas_rgb.shape[0] - 1)
		if atlas_idx is not None:
			keep = atlas_idx[tv, tu] != 0
			yy, xx, d, tu, tv = yy[keep], xx[keep], d[keep], tu[keep], tv[keep]
		zb[yy, xx] = d
		img[yy, xx] = np.clip(atlas_rgb[tv, tu] * light, 0, 255).astype(np.uint8)
	return img


def sprite_rgb(idx, pal, scale=2):
	img = np.full(idx.shape + (3,), 40, np.uint8)
	img[idx != 0] = pal[idx[idx != 0]]
	return np.kron(img, np.ones((scale, scale, 1), np.uint8))


def png_uri(rgb):
	buf = io.BytesIO()
	Image.fromarray(rgb).save(buf, 'PNG', optimize=True)
	return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


def write_gallery(path, entries, models, atlas, palette, names):
	"""One row per house type and climate: the sprite, the model from the game's view and from the other three
	sides, and how well it fits; worst fits first, to check them by eye rather than by score alone."""
	rgb = palette[atlas.img]
	climate_names = ('temperate', 'arctic', 'tropic', 'toyland')
	rows = []
	for e in sorted(entries, key=lambda e: e['iou'] if e['iou'] is not None else 2):
		tris = np.array(models[e['model']], float).reshape(-1, 6).tolist()
		cells = [f'<img src="{png_uri(sprite_rgb(e["idx"], palette))}">'] + \
			[f'<img src="{png_uri(render(tris, rgb, t, atlas_idx=atlas.img))}">' for t in range(4)]
		parts = '<br>'.join(f'{p["kind"]} x {p["box"][0]}-{p["box"][1]} y {p["box"][2]}-{p["box"][3]} walls {p["e"]} roof {p["r"]}' + (f' inset {p["inset"]}' if 'inset' in p else '') for p in e['parts'])
		iou = '' if e['iou'] is None else f'{e["iou"]:.3f}'
		rows.append(f'<tr><th>{e["house"]} (0x{e["house"]:02X})<br>{names[e["house"]]}<br>{climate_names[e["climate"]]}, '
			f'sprite {e["sprite"]}</th><td>{iou}</td><td class=p>{parts}</td>' + ''.join(f'<td>{c}</td>' for c in cells) + '</tr>')
	with open(path, 'w') as f:
		f.write('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>House models: fit gallery</title>\n'
			'<style>body{font:13px sans-serif;background:#222;color:#ddd}table{border-collapse:collapse}'
			'td,th{border-bottom:1px solid #444;padding:4px 8px;vertical-align:bottom;text-align:left}'
			'th{font-weight:normal;vertical-align:middle;white-space:nowrap}td.p{font-size:11px;color:#aaa;white-space:nowrap}'
			'img{image-rendering:pixelated;display:block}</style></head><body>\n'
			'<h1>House models: fit gallery</h1><p>Generated by mqtt-test/models/house_models.py from OpenGFX (GPL v2). '
			'Each row: the sprite (colour variant 0), then the model from the game\'s view and turned a quarter, a half and '
			'three quarters about the tile. Sorted by overlap (intersection over union of outline and sprite), worst first.</p>\n'
			'<table><tr><th>House</th><th>Overlap</th><th>Parts</th><th>Sprite</th><th>Game view</th><th>¼ turn</th>'
			'<th>½ turn</th><th>¾ turn</th></tr>\n')
		f.write('\n'.join(rows))
		f.write('\n</table></body></html>\n')


def house_names():
	text = open(os.path.join(REPO, 'src/table/town_land.h')).read()
	text = text[text.index('_original_house_specs[] = {'):]
	names = [m.title().replace('_', ' ') for m in re.findall(r'STR_TOWN_BUILDING_NAME_(\w+?)_\d+', text)]
	return names[:110]


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('ogfx', help='OpenGFX source checkout')
	ap.add_argument('-o', '--out', default=os.path.join(REPO, 'mqtt-test', 'house_models.js'))
	ap.add_argument('--preview', help='write the atlas, a fit report and a gallery page (every model next to its sprite) to this directory')
	ap.add_argument('--houses', help='only these house types, e.g. 11,12,20-23 (for trying changes; the output is incomplete)')
	args = ap.parse_args()
	only = None
	if args.houses:
		only = set()
		for a in args.houses.split(','):
			lo, _, hi = a.partition('-')
			only.update(range(int(lo), int(hi or lo) + 1))

	consts = sprite_constants()
	rows = house_draw_data(consts)
	climates = house_climates()
	tables = ogfx.load_climates(args.ogfx, os.path.join(REPO, 'src/table/landscape_sprite.h'))
	atlas = Atlas()
	palette = None
	models, model_ids, colours, heights = [], {}, [], []
	table = [[None] * 110 for _ in range(4)]  # climate -> house -> [model per variant]
	report, gallery = [], []
	images_by_climate = {c: SpriteImages(args.ogfx, tables[c]) for c in range(4)}
	for house in range(110):
		if only is not None and house not in only:
			continue
		for climate in sorted(climates[house]):
			images = images_by_climate[climate]
			variants = []
			for var in range(4):
				row = rows[house << 4 | var << 2 | 3]  # building stage 3: complete
				tris, info, roof = build_model(row, images, atlas, multi=True)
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
				if var == 0 and row['sprite']:
					g = images.get(row['sprite'], row['pal'])
					if g is not None:
						gallery.append(dict(house=house, climate=climate, sprite=row['sprite'], idx=g[0], model=model_ids[key],
							iou=info.get('iou'), parts=info.get('parts', [])))
			table[climate][house] = variants
	png, aw, ah = atlas.png(palette, transparent=True)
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
		write_gallery(os.path.join(args.preview, 'gallery.html'), gallery, models, atlas, palette, house_names())


if __name__ == '__main__':
	main()
