#!/usr/bin/env python3
"""Build textures and 3D models for the dashboard's 3D world view from OpenGFX: everything but houses.

    python3 tile_models.py OPENGFX_DIR [-o ../tile_models.js] [--preview DIR]

OPENGFX_DIR is a checkout of https://github.com/OpenTTD/OpenGFX (GPL v2, like OpenTTD). Houses are made by
house_models.py; this makes the rest, picking sprites as OpenTTD's drawing code does:

- Ground: grass (by density), rough land, rocks, farm fields, snow or desert (by density) and water,
  from the flat ground sprites (src/clear_cmd.cpp, src/table/clear_land.h). Each is unprojected onto the
  tile, so the 3D view lays it over the terrain whatever the slope.
- Rail: every combination of the six track pieces on a flat tile, composed as DrawTrackBits does: one
  combined track and ballast sprite for one piece or two parallel ones, else the junction ground with each
  piece drawn over it. Level crossings for both axes.
- Road: every combination of the four road halves (src/table/road_land.h), with grass verges, town pavement
  or snow, as DrawRoadBits does.
- Trees: each tree sprite (fully grown) on two crossed upright quads, with its transparent pixels kept,
  for every tree layout in src/table/tree_land.h.
- Industries: every original industry tile (src/table/industry_land.h, complete stage) as a textured box
  with a flat, gabled or hipped roof fitted to its sprite, exactly as house_models.py does for houses. A tile
  whose sprite is mostly foliage (plantations, forests) stands upright on two crossed quads instead, as trees do.
- Stations, depots and objects: each sprite layout in src/table/station_land.h, track_land.h, road_land.h and
  object_land.h, its ground sprite on the tile and each of its parts fitted with a box inside the part's
  bounding box. Texels that the game draws in the owner's company colour are marked, so the view can recolour
  them per company. Layouts with a sprite from OpenGFX's extra set (drive-through stops, waypoints, airports,
  shores), which this does not read, are left out.

The result is one JavaScript file with a texture atlas (an 8-bit PNG and a mask: transparent, opaque, or opaque
in the company colour) and the ground texture coordinates and model triangles.
"""

import argparse
import base64
import io
import json
import os
import re
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ogfx  # noqa: E402
import house_models as hm  # noqa: E402

REPO = hm.REPO
FLAT_FACE = [(0, 0, 0), (16, 0, 0), (16, 16, 0), (0, 16, 0)]  # tile corners N, W, S, E in game units


class MaskedAtlas(hm.Atlas):
	"""The house atlas, plus a transparency mask: texels that are transparent in the sprite stay transparent.

	Each rectangle gets a border of PAD texels copied from its edge, so the first few mipmap levels, which the
	view uses at most, do not bleed neighbouring textures into a tile's edges.
	"""

	PAD = 4

	def __init__(self, width=2048):
		super().__init__(width)
		self.mask = np.ones((4096, width), np.uint8)

	def add(self, tex, mask=None):
		if mask is None:
			mask = np.ones(tex.shape, bool)
		key = hm.hashlib.sha1(tex.tobytes() + mask.tobytes() + bytes(tex.shape[:2])).digest()
		if key in self.cache:
			return self.cache[key]
		h, w = tex.shape
		P = self.PAD
		if self.x + w + 2 * P > self.w:
			self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
		while self.y + h + 2 * P > self.img.shape[0]:
			self.img = np.concatenate([self.img, np.zeros_like(self.img)])
			self.mask = np.concatenate([self.mask, np.ones_like(self.mask)])
		self.img[self.y:self.y + h + 2 * P, self.x:self.x + w + 2 * P] = np.pad(tex, P, mode='edge')
		self.mask[self.y:self.y + h + 2 * P, self.x:self.x + w + 2 * P] = np.pad(mask.astype(np.uint8), P, mode='edge')
		pos = (self.x + P, self.y + P)
		self.x += w + 2 * P
		self.row_h = max(self.row_h, h + 2 * P)
		self.cache[key] = pos
		return pos

	def mask_png(self, h):
		if self.mask.shape[0] < h:
			self.mask = np.concatenate([self.mask, np.ones((h - self.mask.shape[0], self.w), np.uint8)])
		# 0 transparent, 255 opaque, 128 opaque in the company colour.
		im = Image.fromarray(np.array([0, 255, 128], np.uint8)[self.mask[:h]], 'L')
		buf = io.BytesIO()
		im.save(buf, 'PNG', optimize=True)
		return buf.getvalue()


# ---------------------------------------------------------------- OpenTTD tables

def array_values(path, name, consts):
	"""The values of a C array of sprite ids, as numbers."""
	text = open(os.path.join(REPO, path)).read()
	body = re.search(re.escape(name) + r'\[[^\]]*\]\s*=\s*\{(.*?)\};', text, re.S).group(1)
	out = []
	for tok in re.findall(r'0x[0-9A-Fa-f]+|\d+|[A-Z_][A-Z0-9_]*', re.sub(r'/\*.*?\*/|//[^\n]*', '', body, flags=re.S)):
		out.append(int(tok, 0) if tok[0].isdigit() else consts[tok])
	return out


def industry_draw_data(consts):
	text = open(os.path.join(REPO, 'src/table/industry_land.h')).read()
	body = text[text.index('_industry_draw_tile_data[NEW_INDUSTRYTILEOFFSET * 4] = {'):]
	body = body[:body.index('};')]
	rows = []
	for line in re.findall(r'^\s*M\((.*)\),?\s*$', body, re.M):
		f = [a.strip() for a in line.split(',')]

		def num(s):
			# A sprite drawn in the industry's random colour carries a flag (1 << PALETTE_MODIFIER_COLOUR):
			# drop it, so it keeps the sheet's own colours.
			s = s.split('|')[0].strip()
			if s in ('PAL_NONE', '0'):
				return 0
			return int(s, 0) if s[0].isdigit() else consts[s]
		rows.append(dict(ground=num(f[0]), gpal=num(f[1]), sprite=num(f[2]), pal=num(f[3]),
			dx=int(f[4]), dy=int(f[5]), sx=int(f[6]), sy=int(f[7]), sz=int(f[8]), proc=int(f[9])))
	assert len(rows) == 175 * 4, len(rows)
	return rows


def tree_tables():
	text = open(os.path.join(REPO, 'src/table/tree_land.h')).read()
	xy = text[text.index('_tree_layout_xy[][4] = {'):]
	xy = xy[:xy.index('};')]
	layout_xy = [[(int(a), int(b)) for a, b in re.findall(r'\{\s*(\d+),\s*(\d+)\s*\}', row)]
		for row in re.findall(r'\{\s*(\{[^{}]*\}(?:\s*,\s*\{[^{}]*\}){3})\s*\}', xy)]
	body = text[text.index('_tree_layout_sprite[164 + (79 - 48 + 1)][4] = {'):]
	body = body[:body.index('};')]
	sprites = []
	for row in re.findall(r'^\s*\{\s*(\{.*\})\s*\},?\s*//', body, re.M):
		sprites.append([(int(s, 0), p) for s, p in re.findall(r'\{\s*(0x[0-9A-Fa-f]+|\d+),\s*(\w+)\s*\}', row)])
	assert len(layout_xy) == 4 and len(sprites) == 196, (len(layout_xy), len(sprites))
	return layout_xy, sprites


# ---------------------------------------------------------------- ground

def composite(images, layers):
	"""Draw sprites (id, palette) over each other at the same origin, as DrawGroundSprite does: (indices, origin)."""
	got = [images.get(sid, pal) for sid, pal in layers if sid]
	got = [g for g in got if g is not None]
	if not got:
		return None
	x0 = min(g[2].xoff for g in got)
	y0 = min(g[2].yoff for g in got)
	x1 = max(g[2].xoff + g[2].w for g in got)
	y1 = max(g[2].yoff + g[2].h for g in got)
	out = np.zeros((y1 - y0, x1 - x0), np.uint8)
	for idx, _, s in got:
		region = out[s.yoff - y0:s.yoff - y0 + s.h, s.xoff - x0:s.xoff - x0 + s.w]
		np.copyto(region, idx, where=idx != 0)
	return out, (x0, y0)


def ground_entry(images, atlas, layers):
	"""Atlas texture coordinates [u, v] of the tile's corners N, W, S, E for these ground sprites, or None."""
	c = composite(images, layers)
	if c is None:
		return None
	idx, origin = c
	tex, uv = hm.face_texture(FLAT_FACE, idx, origin)
	tex = hm.fill_holes(tex)
	ox, oy = atlas.add(tex)
	return [round(float(v), 2) for k in range(4) for v in (ox + uv[k][0], oy + uv[k][1])], tex


TRACK_X, TRACK_Y, TRACK_UPPER, TRACK_LOWER, TRACK_LEFT, TRACK_RIGHT = 1, 2, 4, 8, 16, 32


def rail_layers(c, bits):
	"""Sprites DrawTrackBits draws for these track bits on a flat tile with grass (normal rail)."""
	track_y, track_ns, ground = c['SPR_RAIL_TRACK_Y'], c['SPR_RAIL_TRACK_N_S'], c['SPR_RAIL_TRACK_BASE']
	single = {TRACK_X: 'SPR_RAIL_SINGLE_X', TRACK_Y: 'SPR_RAIL_SINGLE_Y', TRACK_UPPER: 'SPR_RAIL_SINGLE_NORTH',
		TRACK_LOWER: 'SPR_RAIL_SINGLE_SOUTH', TRACK_LEFT: 'SPR_RAIL_SINGLE_WEST', TRACK_RIGHT: 'SPR_RAIL_SINGLE_EAST'}
	whole = {TRACK_Y: track_y, TRACK_X: track_y + 1, TRACK_UPPER: track_y + 2, TRACK_LOWER: track_y + 3,
		TRACK_RIGHT: track_y + 4, TRACK_LEFT: track_y + 5, TRACK_X | TRACK_Y: track_y + 6,
		TRACK_UPPER | TRACK_LOWER: track_ns, TRACK_LEFT | TRACK_RIGHT: track_ns + 1}
	if bits in whole:
		return [(whole[bits], 0)]
	# A junction: the ground sprite that leaves uncovered the edge no track reaches, then each piece.
	if not bits & (TRACK_X | TRACK_UPPER | TRACK_RIGHT):
		off = 0
	elif not bits & (TRACK_X | TRACK_LOWER | TRACK_LEFT):
		off = 1
	elif not bits & (TRACK_Y | TRACK_UPPER | TRACK_LEFT):
		off = 2
	elif not bits & (TRACK_Y | TRACK_LOWER | TRACK_RIGHT):
		off = 3
	else:
		off = 4
	return [(ground + off, 0)] + [(c[single[b]], 0) for b in (TRACK_X, TRACK_Y, TRACK_UPPER, TRACK_LOWER, TRACK_LEFT, TRACK_RIGHT) if bits & b]


ROAD_OFFSETS = [0, 18, 17, 7, 16, 0, 10, 5, 15, 8, 1, 4, 9, 3, 6, 2]  # GetRoadSpriteOffset on flat ground
NUM_SLOPES = 19


def build_ground(images, atlas, c, consts_arrays):
	"""{name: corner uvs} for one climate, and {name: texture} for the mean colours."""
	grass, snow, farmland, rough = consts_arrays
	out, texs = {}, {}

	def put(name, layers):
		e = ground_entry(images, atlas, layers)
		if e is not None:
			out[name], texs[name] = e
	for d in range(4):
		put(f'grass{d}', [(grass[d], 0)])
		put(f'snow{d}', [(snow[d], 0)])
	for k, sid in enumerate(rough[:5]):
		put(f'rough{k}', [(sid, 0)])
	put('rocks', [(c['SPR_FLAT_ROCKY_LAND_1'], 0)])
	for k, sid in enumerate(farmland):
		put(f'fields{k}', [(sid, 0)])
	put('water', [(c['SPR_FLAT_WATER_TILE'], 0)])
	put('bare', [(c['SPR_FLAT_BARE_LAND'], 0)])
	for bits in range(1, 64):
		put(f'rail{bits}', rail_layers(c, bits))
	for bits in range(1, 16):
		base = c['SPR_ROAD_Y'] + ROAD_OFFSETS[bits]
		put(f'road{bits}', [(base, 0)])
		put(f'roadp{bits}', [(base - NUM_SLOPES, 0)])
		put(f'roads{bits}', [(base + NUM_SLOPES, 0)])
	for axis in range(2):  # rail axis
		base = c['SPR_CROSSING_OFF_X_RAIL'] + axis
		put(f'cross{axis}', [(base, 0)])
		put(f'crossp{axis}', [(base + 4, 0)])
		put(f'crosss{axis}', [(base + 8, 0)])
	return out, texs


# ---------------------------------------------------------------- trees

def tree_model(images, atlas, sid, pal, consts):
	"""Two crossed upright quads through the tree's foot, both showing the sprite, transparent pixels kept.

	The sprite is drawn from its foot point: a pixel column c across is c/4 game units along x = -y (screen
	right), a row r down is r units lower. The second quad turns that 90 degrees.
	"""
	g = images.get(sid, consts.get(pal, 0) if isinstance(pal, str) else pal)
	if g is None:
		return None, None
	idx, _, s = g
	mask = idx != 0
	if not mask.any():
		return None, None
	tex = hm.fill_holes(idx)
	ox, oy = atlas.add(tex, mask)
	h, w = idx.shape
	c0, c1 = s.xoff, s.xoff + w
	ztop, zbot = -s.yoff, -(s.yoff + h)
	tris = []
	for k, (ax, ay) in enumerate(((-0.25, 0.25), (0.25, 0.25))):
		light = 1.0 if k == 0 else 0.88
		P = [(c0 * ax, c0 * ay, zbot), (c1 * ax, c1 * ay, zbot), (c1 * ax, c1 * ay, ztop), (c0 * ax, c0 * ay, ztop)]
		UV = [(ox, oy + h), (ox + w, oy + h), (ox + w, oy), (ox, oy)]
		V = [(*P[i], *UV[i], light) for i in range(4)]
		tris += [V[0], V[1], V[2], V[0], V[2], V[3]]
	colour = (tex[mask], None)
	return tris, colour


# ---------------------------------------------------------------- sprite layouts (stations, depots, objects)

SLOPES = {'SLOPE_W': 1, 'SLOPE_S': 2, 'SLOPE_E': 4, 'SLOPE_N': 8, 'SLOPE_SW': 3, 'SLOPE_NW': 9, 'SLOPE_NE': 12, 'SLOPE_SE': 6}
CC_INDICES = np.arange(0xC6, 0xCE)  # the company colour ramp, recoloured per company by the game


def split_args(text):
	"""Split on commas that are not inside brackets or braces."""
	out, depth, cur = [], 0, ''
	for ch in text:
		if ch in '([{':
			depth += 1
		elif ch in ')]}':
			depth -= 1
		if ch == ',' and depth == 0:
			out.append(cur.strip())
			cur = ''
		else:
			cur += ch
	if cur.strip():
		out.append(cur.strip())
	return out


def sprite_expr(expr, consts):
	"""(sprite id, drawn in company colour) for an expression like 'SPR_X + SLOPE_SW | (1U << PALETTE_MODIFIER_COLOUR)'."""
	cc = 'PALETTE_MODIFIER_COLOUR' in expr
	expr = re.sub(r'\|\s*\(\s*1U?\s*<<\s*\w+\s*\)', '', expr).strip()
	if expr in ('PAL_NONE', '0', ''):
		return 0, cc

	def ident(m):
		name = m.group(0)
		v = SLOPES.get(name, consts.get(name))
		if v is None:
			raise KeyError(name)
		return str(v)
	try:
		expr = re.sub(r'\b[A-Za-z_]\w*\b', ident, re.sub(r'\b(0x[0-9A-Fa-f]+|\d+)U?\b', r'\1', expr))
	except KeyError:
		return None, cc  # a sprite this script cannot place (from OpenGFX's extra set): the layout is left out
	if not re.fullmatch(r'[0-9xa-fA-F+\-*() ]+', expr):
		raise ValueError(expr)
	return int(eval(expr)), cc  # numbers and + - * only, checked above


def macro_calls(body):
	"""(macro name, argument text) for each macro call or brace initialiser in an array body."""
	body = re.sub(r'/\*.*?\*/|//[^\n]*', '', body, flags=re.S)
	out, i = [], 0
	while i < len(body):
		m = re.compile(r'\s*(?:(\w+)\s*\(|(\{))').match(body, i)
		if not m:
			i += 1
			continue
		name = m.group(1) or '{'
		start = m.end()
		depth, j = 1, start
		while depth:
			if body[j] in '({':
				depth += 1
			elif body[j] in ')}':
				depth -= 1
			j += 1
		out.append((name, body[start:j - 1]))
		i = j
	return out


def read_layouts(path, consts, seq_macro):
	"""Sequences {name: [(dx, dy, dz, sx, sy, sz, sprite, pal, cc)]} and spans {name: [(ground, cc, sequence or None)]}."""
	text = open(os.path.join(REPO, path)).read()
	seqs, spans = {}, {}
	for name, body in re.findall(r'DrawTileSeqStruct (\w+)\[\]\s*=\s*\{(.*?)\n\};', text, re.S):
		items = []
		for macro, args in macro_calls(body):
			a = split_args(args)
			if macro == '{':  # { dx, dy, dz, sx, sy, sz, {img, pal} }
				img = split_args(a[6].strip('{} '))
				row = [int(v, 0) for v in a[:6]] + [img[0], img[1]]
			elif macro in ('TILE_SEQ_CHILD', 'TILE_SEQ_GROUND'):
				continue  # drawn over its parent, not a building of its own
			else:
				row = seq_macro(macro, a)
				if row is None:
					continue
			sid, cc = sprite_expr(row[6], consts)
			pal, _ = sprite_expr(row[7], consts) if len(row) > 7 else (0, False)
			pal = pal or 0
			if row[2] in (0x80, -128):
				continue
			items.append((*row[:6], sid, pal, cc))
		seqs[name] = items
	for m in re.finditer(r'DrawTileSpriteSpan>?\s+(\w+)(?:\[\])?\s*=?\s*\{', text):
		start = m.end()
		depth, j = 1, start
		while depth:
			depth += {'{': 1, '}': -1}.get(text[j], 0)
			j += 1
		spans[m.group(1)] = span_lines(text[start:j - 1], consts)
	return seqs, spans


def span_lines(body, consts):
	"""The lines (ground, cc, sequence name or None) of a span array; None for a null line. Nested braces, as in a
	std::array initialiser, are looked through."""
	lines = []
	for macro, args in macro_calls(body):
		a = split_args(args)
		if macro == 'TILE_SPRITE_NULL':
			lines.append(None)
		elif macro in ('TILE_SPRITE_LINE', 'TILE_SPRITE_LINE_NOTHING'):
			g, cc = sprite_expr(a[0], consts)
			lines.append((g, cc, a[1].strip() if len(a) > 1 else None))
		elif macro == '{' and a and a[0].startswith('{') and '{' not in a[0][1:]:
			img = split_args(a[0].strip('{} '))
			g, cc = sprite_expr(img[0], consts)
			lines.append((g, cc, a[1].strip() if len(a) > 1 else None))
		elif macro == '{':
			lines += span_lines(args, consts)
	return lines


def seq_station(macro, a):
	if macro == 'TILE_SEQ_LINE':
		return [int(v, 0) for v in a[:6]] + [a[6], 'PAL_NONE']
	if macro == 'TILE_SEQ_LINE_PAL':
		return [int(v, 0) for v in a[:6]] + [a[6], a[7]]
	return None


def seq_track(macro, a):  # TILE_SEQ_LINE(img, dx, dy, sx, sy), 23 high
	return [int(a[1]), int(a[2]), 0, int(a[3]), int(a[4]), 23, a[0], 'PAL_NONE'] if macro == 'TILE_SEQ_LINE' else None


def seq_road(macro, a):  # TILE_SEQ_LINE(img, pal, dx, dy, sx, sy), 20 high
	return [int(a[2]), int(a[3]), 0, int(a[4]), int(a[5]), 20, a[0], a[1]] if macro == 'TILE_SEQ_LINE' else None


def seq_object(macro, a):  # TILE_SEQ_LINE(sz, img), the whole tile
	return [0, 0, 0, 16, 16, int(a[0]), a[1], 'PAL_NONE'] if macro == 'TILE_SEQ_LINE' else None


class ShiftedImages:
	"""Sprites as if drawn dz units lower, so a part standing at height dz can be fitted from z = 0."""

	def __init__(self, images, dz):
		self.images, self.dz = images, dz
		self.sheets = images.sheets

	def get(self, sid, pal):
		g = self.images.get(sid, pal)
		if g is None or not self.dz:
			return g
		idx, p, s = g
		return idx, p, ogfx.Sprite(s.file, s.x, s.y, s.w, s.h, s.xoff, s.yoff + self.dz)


class CompanyColourAtlas:
	"""Adds textures to the atlas with their company colour texels marked in the mask (value 2), when cc is set."""

	def __init__(self, atlas, cc):
		self.atlas, self.cc = atlas, cc

	def add(self, tex, mask=None):
		m = np.ones(tex.shape, np.uint8) if mask is None else mask.astype(np.uint8)
		if self.cc:
			m = np.where(np.isin(tex, CC_INDICES) & (m > 0), 2, m)
		return self.atlas.add(tex, m)


def layout_model(images, atlas, ground, ground_cc, seq):
	"""Triangles for a sprite layout: its ground sprite on the tile, and each part fitted with a box as a house is."""
	tris = []
	if ground is None or (ground and images.get(ground, 0) is None):
		return None
	if ground:
		row = dict(ground=ground, gpal=0, sprite=0, pal=0, dx=0, dy=0, sx=16, sy=16, sz=0, proc=0)
		tris += hm.build_model(row, images, CompanyColourAtlas(atlas, ground_cc))[0]
	for dx, dy, dz, sx, sy, sz, sid, pal, cc in seq or []:
		if sid == 0:
			continue
		if sid is None or images.get(sid, pal) is None:
			return None  # a part from outside the base sheets (OpenGFX's extra set): leave the whole layout out
		if sx < 1 or sy < 1 or sz < 1:
			# Too thin to fit a box (a buoy): show the sprite upright, as a tree is.
			t, _ = tree_model(ShiftedImages(images, dz), CompanyColourAtlas(atlas, cc), sid, pal, {})
			tris += [(x + dx, y + dy, z + dz, u, v, l) for x, y, z, u, v, l in (t or [])]
			continue
		row = dict(ground=0, gpal=0, sprite=sid, pal=pal, dx=dx, dy=dy, sx=sx, sy=sy, sz=sz, proc=0)
		part, _, _ = hm.build_model(row, ShiftedImages(images, dz), CompanyColourAtlas(atlas, cc))
		tris += [(x, y, z + dz, u, v, l) for x, y, z, u, v, l in part]
	return tris


def foliage(images, sid, pal, palette):
	"""Share of a sprite's opaque pixels that are green: plantations and forests are rows of trees, not buildings."""
	g = images.get(sid, pal)
	if g is None:
		return 0.0
	idx = g[0]
	px = palette[idx[idx != 0]].astype(int)
	if not len(px):
		return 0.0
	green = (px[:, 1] > px[:, 0] * 1.1) & (px[:, 1] > px[:, 2] * 1.1)
	return float(green.mean())


def foliage_model(row, images, atlas):
	"""Ground, and the sprite on two crossed upright quads through the tile's centre, standing on the ground."""
	tris = hm.build_model(dict(row, sprite=0), images, atlas)[0] if row['ground'] else []
	g = images.get(row['sprite'], row['pal'])
	idx, _, sp = g
	# Seen from the tile's centre (8, 8, 0), which is 16 pixels below its north corner on screen.
	sx, sy = hm.screen((row['dx'], row['dy'], 0))
	moved = ogfx.Sprite(sp.file, sp.x, sp.y, sp.w, sp.h, sp.xoff + int(sx), sp.yoff + int(sy) - 16)
	rows = np.nonzero((idx != 0).any(axis=1))[0]
	lift = max(0, moved.yoff + int(rows.max()) + 1)  # so the lowest opaque row stands on the ground
	moved.yoff -= lift

	class One:
		sheets = images.sheets

		def get(self, sid, pal):
			return idx, g[1], moved
	quads, _ = tree_model(One(), atlas, row['sprite'], row['pal'], {})
	return tris + [(x + 8, y + 8, z, u, v, l) for x, y, z, u, v, l in quads or []]


# ---------------------------------------------------------------- main

def rounded(tris, step=2):
	return [round(v * step) / step if k < 3 else round(v, 2) for t in tris for k, v in enumerate(t)]


def colour_of(pixels, palette):
	if pixels is None or not len(pixels):
		return None
	rgb = palette[np.asarray(pixels).flatten()].astype(float).mean(axis=0)
	return '#%02x%02x%02x' % tuple(int(round(v)) for v in rgb)


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument('ogfx', help='OpenGFX source checkout')
	ap.add_argument('-o', '--out', default=os.path.join(REPO, 'mqtt-test', 'tile_models.js'))
	ap.add_argument('--preview', help='write the atlas and a fit report to this directory')
	args = ap.parse_args()

	consts = hm.sprite_constants()
	tables = ogfx.load_climates(args.ogfx, os.path.join(REPO, 'src/table/landscape_sprite.h'))
	images = {c: hm.SpriteImages(args.ogfx, tables[c]) for c in range(4)}
	atlas = MaskedAtlas()
	arrays = (array_values('src/table/clear_land.h', '_clear_land_sprites_grass', consts),
		array_values('src/table/clear_land.h', '_clear_land_sprites_snow_desert', consts),
		array_values('src/table/clear_land.h', '_clear_land_sprites_farmland', consts),
		array_values('src/table/clear_land.h', '_landscape_clear_sprites_rough', consts))

	palette = None
	ground, ground_colours = [], []
	for climate in range(4):
		g, texs = build_ground(images[climate], atlas, consts, arrays)
		if palette is None:
			palette = hm.merged_palette(next(iter(images[climate].sheets.values()))[1])
		ground.append(g)
		ground_colours.append({k: colour_of(t, palette) for k, t in texs.items()})
	# Coasts: the shore sprites are in OpenGFX's extra set, which this does not read; use the tropical sand.
	for climate in range(4):
		ground[climate]['sand'] = ground[2]['snow3']
		ground_colours[climate]['sand'] = ground_colours[2]['snow3']

	models, model_ids, colours, heights = [], {}, [], []

	def add_model(tris, colour):
		flat = rounded(tris)
		key = json.dumps(flat)
		if key not in model_ids:
			model_ids[key] = len(models)
			models.append(flat)
			colours.append(colour)
			heights.append(max([t[2] for t in tris] or [0]))
		return model_ids[key]

	# Trees: one model per sprite, then per layout row the models of its four trees.
	layout_xy, layout_sprites = tree_tables()
	tree_models = {}
	trees = []
	for row in layout_sprites:
		ids = []
		for sid, pal in row:
			key = (sid, pal)
			if key not in tree_models:
				# Trees are the same sprites in every climate (they are outside the replaced ranges); use temperate,
				# else the first climate that has the sprite.
				tris, col = None, None
				for climate in (0, 1, 2, 3):
					tris, col = tree_model(images[climate], atlas, sid + 3, consts.get(pal, 0) if pal != 'PAL_NONE' else 0, consts)
					if tris:
						break
				tree_models[key] = add_model(tris, colour_of(col[0], palette)) if tris else -1
			ids.append(tree_models[key])
		trees.append(ids)

	# Industries: per climate, per original industry tile.
	rows = industry_draw_data(consts)
	industries = [[-1] * 175 for _ in range(4)]
	report = []
	fits = {}
	for climate in range(4):
		for gfx in range(175):
			row = rows[gfx * 4 + 3]
			if not row['sprite'] and not row['ground']:
				continue
			key = (climate, gfx)
			if row['sprite'] and foliage(images[climate], row['sprite'], row['pal'], palette) > 0.6:
				tris = foliage_model(row, images[climate], atlas)
				fi = images[climate].get(row['sprite'], row['pal'])[0]
				industries[climate][gfx] = add_model(tris, colour_of(fi[fi != 0], palette))
				report.append(dict(gfx=gfx, climate=climate, sprite=row['sprite'], kind='foliage'))
				continue
			tris, info, roof = hm.build_model(row, images[climate], atlas)
			if not tris:
				continue
			industries[climate][gfx] = add_model(tris, hm.mean_colour(roof, palette))
			report.append(dict(gfx=gfx, climate=climate, sprite=row['sprite'], **info))
			fits[key] = info

	# Stations (by type, then tile graphics), depots (by direction) and objects, from their sprite layouts.
	st_seqs, st_spans = read_layouts('src/table/station_land.h', consts, seq_station)
	tr_seqs, tr_spans = read_layouts('src/table/track_land.h', consts, seq_track)
	rd_seqs, rd_spans = read_layouts('src/table/road_land.h', consts, seq_road)
	ob_seqs, ob_spans = read_layouts('src/table/object_land.h', consts, seq_object)
	station_spans = ['_station_display_datas_rail', None, '_station_display_datas_truck', '_station_display_datas_bus',
		'_station_display_datas_oilrig', '_station_display_datas_dock', '_station_display_datas_buoy',
		'_station_display_datas_waypoint', '_station_display_datas_road_waypoint']  # by StationType

	def span_models(images, lines, seqs, hq=False):
		out = []
		for line in lines:
			if line is None:
				out.append(-1)
				continue
			ground, gcc, seq_name = line
			seq = list(seqs.get(seq_name, [])) if seq_name else []
			if hq:
				# A headquarters draws its building as its "ground" sprite: fit that like a part, in company colour.
				seq = [(0, 0, 0, 16, 16, 60, ground, 0, True)] + [p[:8] + (True,) for p in seq]
				ground = 0
			tris = layout_model(images, atlas, ground, gcc, seq)
			out.append(add_model(tris, None) if tris else -1)
		return out
	stations, rail_depots, road_depots, objects, hq = [], [], [], [], []
	for climate in range(4):
		im = images[climate]
		stations.append([span_models(im, st_spans[n], st_seqs) if n else [] for n in station_spans])
		rail_depots.append(span_models(im, tr_spans['_depot_gfx_table'], tr_seqs))
		road_depots.append(span_models(im, rd_spans['_road_depot'], rd_seqs))
		objects.append(span_models(im, ob_spans['_objects'], ob_seqs))
		hq.append(span_models(im, ob_spans['_object_hq'], ob_seqs, hq=True))

	png, aw, ah = atlas.png(palette)
	mask = atlas.mask_png(ah)
	data = dict(
		source='OpenGFX (GPL v2), https://github.com/OpenTTD/OpenGFX; generated by mqtt-test/models/tile_models.py',
		atlas=base64.b64encode(png).decode(), mask=base64.b64encode(mask).decode(), atlas_w=aw, atlas_h=ah,
		# ground[climate][name] = atlas texels [u, v] of the tile's corners N (0, 0), W (1, 0), S (1, 1), E (0, 1).
		ground=ground, ground_colours=ground_colours,
		# Per model: triangles as [x, y, z, u, v, light] in game units (a tile is 16) and atlas texels.
		models=models, colours=colours, heights=heights,
		# trees[layout row] = model of each of its four trees; tree_xy[k] = where they stand, in game units.
		trees=trees, tree_xy=layout_xy,
		# industries[climate][industry tile] = model, or -1.
		industries=industries,
		# stations[climate][station type][tile graphics], rail_depots / road_depots[climate][direction NE SE SW NW],
		# objects[climate][transmitter, lighthouse, statue, owned land], hq[climate][size * 4 + part (y * 2 + x)]:
		# models, or -1. Texels in the company colour have alpha 128 in the mask.
		stations=stations, rail_depots=rail_depots, road_depots=road_depots, objects=objects, hq=hq,
	)
	with open(args.out, 'w') as f:
		f.write('/* 3D view textures and models derived from OpenGFX sprites. OpenGFX is GPL v2: https://github.com/OpenTTD/OpenGFX\n')
		f.write(' * Generated by mqtt-test/models/tile_models.py; do not edit. */\n')
		f.write('window.TILE_MODELS = ')
		json.dump(data, f, separators=(',', ':'))
		f.write(';\n')
	n_ind = sum(1 for c in industries for m in c if m >= 0)
	print(f'{len(models)} models ({n_ind} industry tiles), {sum(len(g) for g in ground)} ground textures, '
		f'atlas {aw}x{ah} ({(len(png) + len(mask)) // 1024} kB), {os.path.getsize(args.out) // 1024} kB in {args.out}')
	if args.preview:
		os.makedirs(args.preview, exist_ok=True)
		open(os.path.join(args.preview, 'atlas.png'), 'wb').write(png)
		open(os.path.join(args.preview, 'mask.png'), 'wb').write(mask)
		json.dump(report, open(os.path.join(args.preview, 'fits.json'), 'w'), indent=1)


if __name__ == '__main__':
	main()
