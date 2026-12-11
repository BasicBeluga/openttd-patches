#!/usr/bin/env python3
"""Build textures and 3D models for the dashboard's 3D world view from OpenGFX: everything but houses.

    python3 tile_models.py OPENGFX_DIR [-o ../tile_models.js] [--preview DIR]

OPENGFX_DIR is a checkout of https://github.com/OpenTTD/OpenGFX (GPL v2, like OpenTTD). Houses are made by
house_models.py; this makes the rest, picking sprites as OpenTTD's drawing code does:

- Ground: grass (by density), rough land, rocks, farm fields, snow or desert (by density) and water,
  from the flat ground sprites (src/clear_cmd.cpp, src/table/clear_land.h). Each is unprojected onto the
  tile, so the 3D view lays it over the terrain whatever the slope. Shores, water on slopes and tunnel
  entrances are unprojected onto their slope instead; canals get the dikes DrawWaterEdges draws, rivers
  the extra set's banks in the same places (its plain, river-mouth and arctic snow sets).
- Rail: every combination of the six track pieces on a flat tile, composed as DrawTrackBits does: one
  combined track and ballast sprite for one piece or two parallel ones, else the junction ground with each
  piece drawn over it. Level crossings for both axes, and a signal per type, variant and light: its face-on
  sprite extruded into a solid, which the view turns to the way its lamps face.
- Road: every combination of the four road halves (src/table/road_land.h), with grass verges, town pavement
  or snow, as DrawRoadBits does, and tram track on its own or as rails to draw over the road.
- Trees: each tree sprite (fully grown) on two crossed upright quads, with its transparent pixels kept,
  for every tree layout in src/table/tree_land.h.
- Industries: every original industry tile (src/table/industry_land.h, complete stage) as a textured box
  with a flat, gabled or hipped roof fitted to its sprite, exactly as house_models.py does for houses. A tile
  whose sprite is mostly foliage (plantations, forests) stands upright on two crossed quads instead, as trees do.
- Stations, depots, locks and objects: each sprite layout in src/table/station_land.h, track_land.h,
  road_land.h, water_land.h and object_land.h, its ground sprite on the tile and each of its parts fitted with
  a box inside the part's bounding box. Texels that the game draws in the owner's company colour are marked,
  so the view can recolour them per company.
- Bridges: each piece of each original bridge (src/table/bridge_land.h) and the aqueduct, its sprites
  unprojected onto the deck and the railings with transparent pixels kept; ramps rise over the head tile.

Sprites come from the base set and the extra set (ogfxe_extra.pnml), whose blocks go where OpenTTD's
Action 5 handling puts them (src/newgrf/newgrf_act5.cpp); river banks are NewGRF spritesets there.
JGRPP's programmable and no-entry signals come from media/baseset (progsignals.grf, read by grf.py).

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
import tempfile

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grf  # noqa: E402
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

	def __init__(self, width=4096):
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
	"""Draw sprites (id, palette[, (screen dx, dy)]) over each other, by default at the same origin, as
	DrawGroundSprite does: (indices, origin)."""
	got = []
	for layer in layers:
		if not layer[0]:
			continue
		g = images.get(layer[0], layer[1])
		if g is None:
			continue
		if len(layer) > 2:
			idx, p, sp = g
			g = (idx, p, ogfx.Sprite(sp.file, sp.x, sp.y, sp.w, sp.h, sp.xoff + layer[2][0], sp.yoff + layer[2][1]))
		got.append(g)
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


def ground_entry(images, atlas, layers, overlay=False):
	"""Atlas texture coordinates [u, v] of the tile's corners N, W, S, E for these ground sprites, or None.
	An overlay keeps its transparent texels, to be drawn over another ground texture."""
	c = composite(images, layers)
	if c is None:
		return None
	idx, origin = c
	tex, uv = hm.face_texture(FLAT_FACE, idx, origin)
	if overlay:
		ox, oy = atlas.add(tex, tex != 0)
	else:
		tex = hm.fill_holes(tex)
		ox, oy = atlas.add(tex)
	return [round(float(v), 2) for k in range(4) for v in (ox + uv[k][0], oy + uv[k][1])], tex


def ground_entry_sloped(images, atlas, layers, corners):
	"""As ground_entry, for a ground sprite drawn on a slope: corners are the heights of N, W, S, E in game units.

	The sprite is sampled over the tile with each point's height interpolated between the corners, so the texture
	lies on the tile however the slope is split into triangles; it is stored like a flat one (same corner uvs)."""
	c = composite(images, layers)
	if c is None:
		return None
	idx, (ox, oy) = c
	tw = th = 36
	zn, zw, zs, ze = corners
	u = (np.arange(tw) + 0.5) / tw
	v = 1 - (np.arange(th) + 0.5) / th  # row 0 is the E-S edge, as in face_texture
	U, V = np.meshgrid(u, v)
	z = zn * (1 - U) * (1 - V) + zw * U * (1 - V) + zs * U * V + ze * (1 - U) * V
	x, y = U * 16, V * 16
	ix = np.floor((y - x) * 2 - ox).astype(int)
	iy = np.floor(x + y - z - oy).astype(int)
	ok = (ix >= 0) & (iy >= 0) & (ix < idx.shape[1]) & (iy < idx.shape[0])
	tex = np.zeros((th, tw), np.uint8)
	tex[ok] = idx[iy[ok], ix[ok]]
	tex = hm.fill_holes(tex)
	ax, ay = atlas.add(tex)
	uv = [(0, th), (tw, th), (tw, 0), (0, 0)]
	return [round(float(v), 2) for k in range(4) for v in (ax + uv[k][0], ay + uv[k][1])], tex


def slope_corners(tileh):
	"""Heights of corners N, W, S, E (game units, 8 a level) of a slope (bits W 1, S 2, E 4, N 8, steep 16)."""
	bits = [8, 1, 2, 4]
	h = [8 if tileh & b else 0 for b in bits]
	if tileh & 16:  # steep: the corner opposite the low one is two levels up
		low = [k for k in range(4) if not tileh & bits[k]][0]
		h[(low + 2) % 4] = 16
	return h


# Where OpenTTD puts each block of the extra set (Action 5 types, src/newgrf/newgrf_act5.cpp), by sprite constant.
EXTRA_BASES = {'OTTD_GUI': 'SPR_OPENTTD_BASE', 'PRE_SIGNAL': 'SPR_SIGNALS_BASE', 'PRE_SIGNAL_SEMAPHORE_PBS': 'SPR_SIGNALS_BASE',
	'CANALS': 'SPR_CANALS_BASE', 'TRAMWAY': 'SPR_TRAMWAY_BASE', 'RAILTYPE_TUNNELS': 'SPR_RAILTYPE_TUNNEL_BASE',
	'AIRPORTS': 'SPR_AIRPORTX_BASE', 'ROAD_STOPS': 'SPR_ROADSTOP_BASE', 'ROAD_WAYPOINTS': 'SPR_ROAD_WAYPOINTS_BASE',
	'BRIDGE_DECKS': 'SPR_BRIDGE_DECKS_BASE', 'OVERLAY_ROCKS': 'SPR_OVERLAY_ROCKS_BASE', 'AQUEDUCTS': 'SPR_AQUEDUCT_BASE',
	'ONE_WAY_ROAD': 'SPR_ONEWAY_BASE'}
SHORE_SLOTS = [0, 5, 7, 10, 11, 13, 14, 15, 16, 17]  # the extra set's ten shores (newgrf_act5.cpp)
ORIGINAL_SHORES = {1: 1, 2: 2, 6: 3, 0: 4, 4: 6, 3: 8, 7: 9, 5: 12}  # SPR_ORIGINALSHORE_START + n -> SPR_SHORE_BASE + k
SHORE_OF_SLOPE = [0, 1, 2, 3, 4, 16, 6, 7, 8, 9, 17, 11, 12, 13, 14, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 0, 10, 15]


# River banks are NewGRF canal-feature graphics in the extra set (WF_RIVERBANKS), not at a fixed sprite number:
# put each climate's set here. Its layout is DrawWaterEdges': 12 sprites (4 edges, 4 outer corners, 4 inner
# corners) for flat ground, then 12 more for each slope (SE, NE, SW, NW).
# As switch_riverbank_climate picks them: river mouths (suffix m) at height 0, and in the arctic four levels of
# snow on the banks (a, b, c, d) as a river nears and passes the snow line. Each set goes RIVERBANK_STEP apart.
RIVERBANK_BASE = 1 << 20
RIVERBANK_STEP = 64
RIVERBANK_SETS = (
	(('', 'set_riverbank_temperate'), ('m', 'set_rivermouth_temperate')),
	(('', 'set_riverbank_arctic'), ('m', 'set_rivermouth_arctic'), ('a', 'set_riverbank_snow14'),
		('b', 'set_riverbank_snow24'), ('c', 'set_riverbank_snow34'), ('d', 'set_riverbank_snow')),
	(('', 'set_riverbank_tropical'), ('m', 'set_rivermouth_tropical')),
	(('', 'set_riverbank_toyland'), ('m', 'set_rivermouth_toyland')))
RIVER_SLOPE_EDGES = {6: 12, 12: 24, 3: 36, 9: 48}  # tileh: edges offset, as DrawRiverWater picks it


def add_extra(table, extra, c, climate):
	"""Put the extra set's sprites into a climate's sprite table where OpenTTD loads them."""
	for v, (_, name) in enumerate(RIVERBANK_SETS[climate]):
		for n, sp in enumerate(extra.get('SPRITESETS', {}).get(name, [])):
			table[RIVERBANK_BASE + v * RIVERBANK_STEP + n] = sp
	for kind, sprites in extra.items():
		if kind == 'SPRITESETS':
			continue
		if kind == 'COAST_TILES_BASEGFX':
			for n, sp in sprites.items():
				table[c['SPR_SHORE_BASE'] + SHORE_SLOTS[n]] = sp
		elif kind in EXTRA_BASES and c.get(EXTRA_BASES[kind]) is not None:
			for n, sp in sprites.items():
				table[c[EXTRA_BASES[kind]] + n] = sp
	for n, k in ORIGINAL_SHORES.items():
		if c['SPR_ORIGINALSHORE_START'] + n in table:
			table[c['SPR_SHORE_BASE'] + k] = table[c['SPR_ORIGINALSHORE_START'] + n]


def add_jgrpp_signals(table, c, sheet_dir):
	"""JGRPP's own signal sprites, which OpenGFX has no replacement for: programmable signals (progsignals.grf,
	only as a GRF: decoded into a sheet in sheet_dir) and no-entry signals (extra_signals, PNG and NFO)."""
	base = os.path.join(REPO, 'media', 'baseset')
	nfo = os.path.join(base, 'extra_signals', 'extra_signals.nfo')
	png = os.path.join(base, 'extra_signals', 'extra_signals.png')
	for line in open(nfo):
		f = line.split()
		if len(f) >= 9 and f[0].isdigit() and f[1].endswith('.png'):
			table[c['SPR_EXTRASIGNAL_BASE'] + int(f[0])] = ogfx.Sprite(png, *(int(v) for v in f[3:9]))
	sprites = grf.read_v1(os.path.join(base, 'progsignals.grf'))
	width = sum(img.shape[1] + 1 for img, _, _ in sprites if img is not None)
	height = max(img.shape[0] for img, _, _ in sprites if img is not None)
	sheet = np.zeros((height, width), np.uint8)
	x = 0
	path = os.path.join(sheet_dir, 'progsignals.png')
	for n, (img, xo, yo) in enumerate(sprites):
		if img is None:
			continue
		h, w = img.shape
		sheet[:h, x:x + w] = img
		table[c['SPR_PROGSIGNAL_BASE'] + n] = ogfx.Sprite(path, x, 0, w, h, xo, yo)
		x += w + 1
	im = Image.fromarray(sheet, 'P')
	im.putpalette(Image.open(png).getpalette())  # OpenTTD's palette, as the base set's sheets have it
	im.save(path)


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


def build_ground(images, atlas, c, consts_arrays, climate):
	"""{name: corner uvs} for one climate, and {name: texture} for the mean colours."""
	grass, snow, farmland, rough = consts_arrays
	out, texs = {}, {}

	def put(name, layers, overlay=False):
		e = ground_entry(images, atlas, layers, overlay)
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
	# Tram track, as DrawRoadOverlays draws it: on its own, the track with its bed (tramg); on a tile with road,
	# the rails alone over the road (tramo, an overlay that keeps its transparent texels).
	for t in range(1, 16):
		put(f'tramg{t}', [(grass[3], 0), (c['SPR_TRAMWAY_TRAM'] + ROAD_OFFSETS[t], 0)])
		put(f'tramo{t}', [(c['SPR_TRAMWAY_OVERLAY'] + ROAD_OFFSETS[t], 0)], overlay=True)
	for axis in range(2):  # rail axis
		base = c['SPR_CROSSING_OFF_X_RAIL'] + axis
		put(f'cross{axis}', [(base, 0)])
		put(f'crossp{axis}', [(base + 4, 0)])
		put(f'crosss{axis}', [(base + 8, 0)])
	# Water on the slope of a river or a lock's middle, by slope (NW, SW, SE, NE).
	for tileh, name in ((9, 'SPR_WATER_SLOPE_Y_DOWN'), (3, 'SPR_WATER_SLOPE_X_UP'), (6, 'SPR_WATER_SLOPE_Y_UP'), (12, 'SPR_WATER_SLOPE_X_DOWN')):
		e = ground_entry_sloped(images, atlas, [(c[name], 0)], slope_corners(tileh))
		if e is not None:
			out[f'waterslope{tileh}'], texs[f'waterslope{tileh}'] = e
	# Canals: water with dikes on the edges without water next to them, as DrawWaterEdges draws them.
	# canal{wa}_{inner}: wa has a bit per edge with water (NE, SE, SW, NW); inner a bit per corner (E, S, W, N)
	# where both edges have water but the tile across the corner does not.
	def edges(base, wa, inner):
		return ([(base + k, 0) for k in range(4) if not wa >> k & 1] +
			[(base + 4 + k, 0) for k, m in enumerate((3, 6, 12, 9)) if not wa & m] +
			[(base + 8 + k, 0) for k in range(4) if inner >> k & 1])
	dikes = c['SPR_CANAL_DIKES_BASE']
	sets = [(v, RIVERBANK_BASE + k * RIVERBANK_STEP) for k, (v, _) in enumerate(RIVERBANK_SETS[climate])
		if RIVERBANK_BASE + k * RIVERBANK_STEP in images.table]
	for wa in range(16):
		pairs = [k for k, m in enumerate((3, 6, 12, 9)) if wa & m == m]
		for sub in range(1 << len(pairs)):
			inner = sum(1 << k for j, k in enumerate(pairs) if sub >> j & 1)
			put(f'canal{wa}_{inner}', [(c['SPR_FLAT_WATER_TILE'], 0)] + edges(dikes, wa, inner))
			# Rivers: the same, with the extra set's banks (river<set>{wa}_{inner}). river0_0 would be a pond;
			# flat water is the fallback.
			for v, base in sets if wa else ():
				put(f'river{v}{wa}_{inner}', [(c['SPR_FLAT_WATER_TILE'], 0)] + edges(base, wa, inner))
	# Banks of a river flowing down a slope (river<set>{tileh}s{wa}; inner corners are left out there). A
	# mouth is at height 0, so on the flat.
	for tileh, name in ((9, 'SPR_WATER_SLOPE_Y_DOWN'), (3, 'SPR_WATER_SLOPE_X_UP'), (6, 'SPR_WATER_SLOPE_Y_UP'), (12, 'SPR_WATER_SLOPE_X_DOWN')):
		for v, base in sets:
			for wa in range(16) if v != 'm' else ():
				e = ground_entry_sloped(images, atlas, [(c[name], 0)] + edges(base + RIVER_SLOPE_EDGES[tileh], wa, 0), slope_corners(tileh))
				if e is not None:
					out[f'river{v}{tileh}s{wa}'], texs[f'river{v}{tileh}s{wa}'] = e
	# Tunnel entrances (rail, road; by direction): the rear sprite on the slope, the portal's front over it as drawn
	# at the tile's south corner. The tile rises towards the tunnel.
	front_at = tuple(int(v) for v in hm.screen((15, 15, 0)))
	for transport, base in ((0, c['SPR_TUNNEL_ENTRY_REAR_RAIL']), (1, c['SPR_TUNNEL_ENTRY_REAR_ROAD'])):
		for d, tileh in enumerate((12, 6, 3, 9)):
			image = base + d * 2
			e = ground_entry_sloped(images, atlas, [(image, 0), (image + 1, 0, front_at)], slope_corners(tileh))
			if e is not None:
				out[f'tunnel{transport}{d}'], texs[f'tunnel{transport}{d}'] = e
	for tileh in range(1, 31):
		if 14 < tileh and tileh not in (23, 27, 29, 30):  # only these steep slopes exist
			continue
		e = ground_entry_sloped(images, atlas, [(c['SPR_SHORE_BASE'] + SHORE_OF_SLOPE[tileh], 0)], slope_corners(tileh))
		if e is not None:
			out[f'shore{tileh}'], texs[f'shore{tileh}'] = e
	return out, texs


# ---------------------------------------------------------------- bridges

BRIDGE_TYPES = 13  # the original bridges; NewGRF bridges with their own sprites keep the plain deck


def bridge_tables(consts):
	"""Per original bridge type, its seven piece tables (north, south, inner north, inner south, middle odd,
	middle even, heads) as lists of (sprite, palette), from src/table/bridge_land.h."""
	text = re.sub(r'/\*.*?\*/|//[^\n]*', '', open(os.path.join(REPO, 'src/table/bridge_land.h')).read(), flags=re.S)
	arrays = {}
	for name, body in re.findall(r'static const PalSpriteID (\w+)\[\] = \{(.*?)\n\};', text, re.S):
		arrays[name] = [(sprite_expr(a, consts)[0], sprite_expr(b, consts)[0] or 0) for a, b in re.findall(r'\{\s*([^,{}]+?)\s*,\s*([^,{}]+?)\s*\}', body)]
	groups = {name: re.findall(r'\w+', body) for name, body in re.findall(r'static const std::span<const PalSpriteID> (\w+)\[\] = \{(.*?)\};', text, re.S)}
	order = re.findall(r'\w+', re.search(r'_bridge_sprite_table\[MAX_BRIDGES\] = \{(.*?)\};', text, re.S).group(1))
	return [[arrays[n] for n in groups[g]] for g in order[:BRIDGE_TYPES]], arrays['_aqueduct_sprites']


def sample_face(idx, origin, P0, a, b, keep=None, density=2.0):
	"""Texture of the parallelogram P0 + u a + v b (u, v in 0..1) as the sprite shows it, transparent pixels
	kept; keep(points) can drop texels by their 3D position. Returns (tex, mask) or None if nothing shows."""
	P0, a, b = (np.array(v, float) for v in (P0, a, b))
	tw = max(2, int(np.ceil(np.linalg.norm(a) * density)))
	th = max(2, int(np.ceil(np.linalg.norm(b) * density)))
	U, V = np.meshgrid((np.arange(tw) + 0.5) / tw, (np.arange(th) + 0.5) / th)
	pts = P0 + U[..., None] * a + V[..., None] * b
	ix = np.floor((pts[..., 1] - pts[..., 0]) * 2 - origin[0]).astype(int)
	iy = np.floor(pts[..., 0] + pts[..., 1] - pts[..., 2] - origin[1]).astype(int)
	ok = (ix >= 0) & (iy >= 0) & (ix < idx.shape[1]) & (iy < idx.shape[0])
	tex = np.zeros((th, tw), np.uint8)
	tex[ok] = idx[iy[ok], ix[ok]]
	if keep is not None:
		tex[~keep(pts)] = 0
	if not (tex != 0).any():
		return None
	return tex, (tex != 0)


def face_tris(atlas, cc, got, P0, a, b, light):
	tex, mask = got
	m = mask.astype(np.uint8)
	if cc:
		m = np.where(np.isin(tex, CC_INDICES) & (m > 0), 2, m)
	ox, oy = atlas.add(tex, m)
	th, tw = tex.shape
	P0, a, b = (np.array(v, float) for v in (P0, a, b))
	corners = [(P0, 0, 0), (P0 + a, tw, 0), (P0 + a + b, tw, th), (P0 + b, 0, th)]
	q = [(*map(float, p), ox + u, oy + v, light) for p, u, v in corners]
	return [q[0], q[1], q[2], q[0], q[2], q[3]]


def swap_axes(v):
	return (v[1], v[0], v[2])


def bridge_middle_model(images, atlas, back, front, axis):
	"""A middle piece along x (axis 0) or y (1), in game units with the deck at z = 0. The back sprite gives the
	deck, the far railing above it and the fascia below; the front sprite the near railing."""
	tris = []
	sw = (lambda v: v) if axis == 0 else swap_axes
	for (sid, pal), y_at in ((back, 0), (front, 12)):
		g = images.get(sid, pal) if sid else None
		if g is None:
			continue
		idx, _, s = g
		# Sprites are drawn at the tile corner (y_at further for the front), 3 units below the deck.
		ox, oy = hm.screen(sw((0, y_at, -3)))
		origin = (ox + s.xoff, oy + s.yoff)
		faces = []
		if y_at == 0:
			faces.append(((0, 0, 0), (16, 0, 0), (0, 16, 0), 1.0))  # deck
			faces.append(((0, 0, 0), (16, 0, 0), (0, 0, 40), 0.85))  # far railing
			faces.append(((0, 16, -24), (16, 0, 0), (0, 0, 24), 0.9))  # fascia below the deck
		else:
			faces.append(((0, 16, -24), (16, 0, 0), (0, 0, 64), 0.9))  # near railing
		for P0, a, b, light in faces:
			P0, a, b = sw(P0), sw(a), sw(b)
			got = sample_face(idx, origin, P0, a, b)
			if got is not None:
				tris += face_tris(atlas, False, got, P0, a, b, light)
	return tris


def bridge_head_model(images, atlas, sid, pal, direction):
	"""A bridge ramp: deck rising 8 units over the tile towards the bridge, which lies in this direction (0 NE,
	1 SE, 2 SW, 3 NW), with the railing above it and the fascia below. Origin at the tile's lowest corner."""
	g = images.get(sid, pal) if sid else None
	if g is None:
		return []
	idx, _, s = g
	axis = direction & 1  # NE/SW along x
	sw = (lambda v: v) if axis == 0 else swap_axes
	up = direction in (1, 2)  # towards +x / +y the ramp rises with the coordinate
	ramp = lambda t: 8 * t / 16 if up else 8 * (16 - t) / 16

	def deck_z(pts):
		t = pts[..., axis]
		return ramp(t)
	origin = (s.xoff, s.yoff)
	r0, r1 = ramp(0), ramp(16)
	faces = [
		((0, 0, r0), (16, 0, r1 - r0), (0, 16, 0), 1.0, None),
		((0, 0, 0), (16, 0, 0), (0, 0, 48), 0.85, lambda p: p[..., 2] > deck_z(p) + 0.5),
		((0, 16, -16), (16, 0, 0), (0, 0, 32), 0.9, lambda p: p[..., 2] < deck_z(p) - 0.5),
	]
	tris = []
	for P0, a, b, light, keep in faces:
		P0, a, b = sw(P0), sw(a), sw(b)
		got = sample_face(idx, origin, P0, a, b, keep)
		if got is not None:
			tris += face_tris(atlas, False, got, P0, a, b, light)
	return tris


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


# Which way each signal's lamps face, as (x, y), for SignalOffsets: to SW, NE, SE, NW, E, W, S, N. The sprites
# show it: "to south" has its lamps towards the camera, "to north" only the back of its post. The view turns a
# signal model (made facing +x) to these.
SIGNAL_FACING = ((1, 0), (-1, 0), (0, 1), (0, -1), (-0.7071, 0.7071), (0.7071, -0.7071), (0.7071, 0.7071), (-0.7071, -0.7071))
SIGNAL_COLUMN = 0.354  # game units per sprite column (one screen pixel across)
SIGNAL_DEPTH = 0.35  # half the thickness of a signal, game units


def signal_solid(images, atlas, sid):
	"""A signal as a solid facing +x, standing at its foot (0, 0): the face-on sprite extruded through the
	signal's thickness. The front (+x) shows the sprite; the back its outline in a darker grey, as the back of a
	post and lamp case; the sides each take the colour of the texels along the outline's edge. Columns are
	SIGNAL_COLUMN game units wide, rows one unit high."""
	g = images.get(sid, 0)
	if g is None:
		return None
	idx, pal, s = g
	mask = idx != 0
	if not mask.any():
		return None
	h, w = idx.shape
	tex = hm.fill_holes(idx)
	fx, fy = atlas.add(tex, mask)
	# The back: each texel as a palette grey about two thirds as bright.
	greys = [k for k in range(1, 16) if np.ptp(pal[k].astype(int)) < 12]
	lum = pal.astype(float) @ np.array([0.3, 0.59, 0.11])
	grey_of = np.array([min(greys, key=lambda k: abs(lum[k] - lum[i] * 0.65)) for i in range(256)], np.uint8)
	bx, by = atlas.add(grey_of[tex], mask)
	t = SIGNAL_DEPTH
	col = lambda c: (s.xoff + c) * SIGNAL_COLUMN  # noqa: E731 - y of the left edge of column c
	row = lambda r: -(s.yoff + r)  # noqa: E731 - z of the top edge of row r
	tris = []

	def quad(P, UV, light):
		V = [(*P[i], *UV[i], light) for i in range(4)]
		tris.extend([V[0], V[1], V[2], V[0], V[2], V[3]])
	# Front and back, seen from +x and -x: y runs to the right from the front, so the back is its mirror image.
	quad([(t, col(0), row(h)), (t, col(w), row(h)), (t, col(w), row(0)), (t, col(0), row(0))],
		[(fx, fy + h), (fx + w, fy + h), (fx + w, fy), (fx, fy)], 1.0)
	quad([(-t, col(w), row(h)), (-t, col(0), row(h)), (-t, col(0), row(0)), (-t, col(w), row(0))],
		[(bx + w, by + h), (bx, by + h), (bx, by), (bx + w, by)], 0.8)
	m = np.pad(mask, 1)  # m[r + 1, c + 1] is mask[r, c]
	# Sides along columns: where a texel is opaque and its neighbour to the left (right) is not, in runs of rows.
	for side, dc, light in ((0, -1, 0.7), (1, 1, 0.9)):
		for c in range(w):
			edge = m[1:-1, c + 1] & ~m[1:-1, c + 1 + dc]
			r = 0
			while r < h:
				if not edge[r]:
					r += 1
					continue
				r1 = r
				while r1 < h and edge[r1]:
					r1 += 1
				y = col(c + side)
				u = fx + c + 0.5
				quad([(t, y, row(r1)), (-t, y, row(r1)), (-t, y, row(r)), (t, y, row(r))],
					[(u, fy + r1), (u, fy + r1), (u, fy + r), (u, fy + r)], light)
				r = r1
	# Top and bottom: where a texel is opaque and the one above (below) is not, in runs of columns.
	for side, dr, light in ((0, -1, 1.05), (1, 1, 0.6)):
		for r in range(h):
			edge = m[r + 1, 1:-1] & ~m[r + 1 + dr, 1:-1]
			c = 0
			while c < w:
				if not edge[c]:
					c += 1
					continue
				c1 = c
				while c1 < w and edge[c1]:
					c1 += 1
				z = row(r + side)
				v = fy + r + 0.5
				quad([(t, col(c), z), (t, col(c1), z), (-t, col(c1), z), (-t, col(c), z)],
					[(fx + c, v), (fx + c1, v), (fx + c1, v), (fx + c, v)], light)
				c = c1
	return tris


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
	for m in re.finditer(r'DrawTileSpriteSpan[^;{=()&]*?\s(\w+)(?:\[\])?\s*=?\s*\{', text):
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
		elif macro == '{' and a and a[0].startswith('{') and '{' not in a[0][1:] and '(' not in a[0]:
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
	sheet_dir = tempfile.TemporaryDirectory()
	tables = ogfx.load_climates(args.ogfx, os.path.join(REPO, 'src/table/landscape_sprite.h'))
	for climate in range(4):
		tables[climate] = dict(tables[climate])
		add_extra(tables[climate], ogfx.load_extra(args.ogfx, climate), consts, climate)
		add_jgrpp_signals(tables[climate], consts, sheet_dir.name)
	images = {c: hm.SpriteImages(args.ogfx, tables[c]) for c in range(4)}
	atlas = MaskedAtlas()
	arrays = (array_values('src/table/clear_land.h', '_clear_land_sprites_grass', consts),
		array_values('src/table/clear_land.h', '_clear_land_sprites_snow_desert', consts),
		array_values('src/table/clear_land.h', '_clear_land_sprites_farmland', consts),
		array_values('src/table/clear_land.h', '_landscape_clear_sprites_rough', consts))

	palette = None
	ground, ground_colours = [], []
	for climate in range(4):
		g, texs = build_ground(images[climate], atlas, consts, arrays, climate)
		if palette is None:
			palette = hm.merged_palette(next(iter(images[climate].sheets.values()))[1])
		ground.append(g)
		ground_colours.append({k: colour_of(t, palette) for k, t in texs.items()})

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
	station_spans = ['_station_display_datas_rail', '_station_display_datas_airport', '_station_display_datas_truck', '_station_display_datas_bus',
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
	# Signals, as DrawSingleSignal picks the sprite: by type (block, entry, exit, combo, path, one-way
	# path, programmable, no-entry), variant (electric, semaphore), facing (SignalOffsets: to SW, NE, SE, NW, E,
	# W, S, N) and light (red, green). Programmable and no-entry signals are JGRPP's own sprites.
	def signal_sprite(sig_type, variant, image, state):
		if sig_type == 6:
			return consts['SPR_PROGSIGNAL_BASE'] + (0 if variant else 16) + image * 2 + state
		if sig_type == 7:  # always red
			return consts['SPR_EXTRASIGNAL_BASE'] + (0 if variant else 8) + image
		base = consts['SPR_ORIGINAL_SIGNALS_BASE'] if sig_type == 0 and variant == 0 else consts['SPR_SIGNALS_BASE'] - 16
		return base + sig_type * 16 + variant * 64 + image * 2 + state + (64 if sig_type >= 4 else 0)
	signals = []
	for climate in range(4):
		row = []
		for kind in range(16):
			sig_type, variant = kind >> 1, kind & 1
			for state in range(2):
				# The signal to the south: the sprite of a signal seen face on.
				tris = signal_solid(images[climate], atlas, signal_sprite(sig_type, variant, 6, state))
				row.append(add_model(tris, None) if tris else -1)
		signals.append(row)

	# Ship depots and locks (water_land.h). Their water is the ground texture; a lock's walls are offsets from
	# SPR_LOCK_BASE (the variant for locks at sea level).
	wa_seqs, wa_spans = read_layouts('src/table/water_land.h', consts, seq_station)
	for name in wa_seqs:
		if name.startswith('_lock_display'):
			wa_seqs[name] = [p[:6] + (consts['SPR_LOCK_BASE'] + p[6],) + p[7:] for p in wa_seqs[name]]
	water_lines = {k: [(0, False, line[2]) if line else None for line in v] for k, v in wa_spans.items()}

	# Airport tiles that animate (radar, wind sock) have a layout per frame instead; take the first.
	airport = list(st_spans['_station_display_datas_airport'])
	for gfx, name in ((31, 'radar_grass_fence_sw'), (39, 'flag_grass_fence_ne'), (51, 'radar_fence_sw'),
			(52, 'radar_fence_ne'), (73, 'flag_grass_fence_ne_2')):
		airport[gfx] = st_spans['_station_display_datas_airport_' + name][0]
	st_spans['_station_display_datas_airport'] = airport
	stations, rail_depots, road_depots, objects, hq, ship_depots, locks = [], [], [], [], [], [], []
	for climate in range(4):
		im = images[climate]
		stations.append([span_models(im, st_spans[n], st_seqs) for n in station_spans])
		rail_depots.append(span_models(im, tr_spans['_depot_gfx_table'], tr_seqs))
		road_depots.append(span_models(im, rd_spans['_road_depot'], rd_seqs))
		objects.append(span_models(im, ob_spans['_objects'], ob_seqs))
		hq.append(span_models(im, ob_spans['_object_hq'], ob_seqs, hq=True))
		ship_depots.append(span_models(im, water_lines['_shipdepot_display_data'], wa_seqs))
		locks.append(span_models(im, water_lines['_lock_display_data'], wa_seqs))

	# Bridges: per type, transport (rail, road) and axis, a model per middle piece, and per direction and ground
	# (sloped, flat) a ramp; aqueducts (transport 2) from their own sprites. Pillars are drawn as plain columns
	# in the colour of the pillar sprite.
	btables, aqueduct = bridge_tables(consts)
	bridge_mid, bridge_pillar, bridge_head = [], [], []
	for climate in range(4):
		im = images[climate]
		mids, pillars, heads = [], [], []
		for pieces in btables + [None]:
			m_t, p_t, h_t = [], [], []
			for transport in (0, 1) if pieces else (2,):
				m_a, p_a = [], []
				for axis in (0, 1):
					m_p, p_p = [], []
					for piece in range(6):
						row = (pieces[piece][(0 if transport == 0 else 8) + 4 * axis:][:4] if pieces else aqueduct[4 * axis:4 * axis + 4])
						tris = bridge_middle_model(im, atlas, row[0], row[1], axis)
						m_p.append(add_model(tris, None) if tris else -1)
						pg = im.get(*row[2]) if row[2][0] else None
						p_p.append(colour_of(pg[0][pg[0] != 0], palette) if pg is not None else None)
					m_a.append(m_p)
					p_a.append(p_p)
				h_d = []
				for direction in range(4):
					h_f = []
					for flat in (0, 1):
						k = (6 - direction) % 4
						if pieces:
							sid, pal = pieces[6][(0 if transport == 0 else 8) + k + 4 * flat]
						else:
							sid, pal = aqueduct[8 + k]
						tris = bridge_head_model(im, atlas, sid, pal, direction)
						h_f.append(add_model(tris, None) if tris else -1)
					h_d.append(h_f)
				m_t.append(m_a)
				p_t.append(p_a)
				h_t.append(h_d)
			mids.append(m_t)
			pillars.append(p_t)
			heads.append(h_t)
		bridge_mid.append(mids)
		bridge_pillar.append(pillars)
		bridge_head.append(heads)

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
		# bridge_mid[climate][bridge type, or 13 for aqueducts][transport: rail, road; aqueducts only water]
		#   [axis x, y][piece north, south, inner north, inner south, middle odd, middle even]: model with the deck
		#   at z = 0; bridge_pillar[...]: the same, the pillars' colour or null; bridge_head[climate][type][transport]
		#   [direction NE SE SW NW][sloped, flat]: ramp model rising 8 units towards the bridge from the tile's
		#   lowest corner.
		# ship_depots[climate][axis * 2 + part (north, south)], locks[climate][part (middle, lower, upper) * 4 +
		#   direction (uphill: NE SE SW NW)]: models without their water, which is the ground texture.
		ship_depots=ship_depots, locks=locks,
		# signals[climate][(type * 2 + variant) * 2 + green]: a solid signal facing +x, standing at its foot (0, 0);
		# signal_facing[SignalOffsets]: the (x, y) to turn it to.
		signals=signals, signal_facing=SIGNAL_FACING,
		bridge_mid=bridge_mid, bridge_pillar=bridge_pillar, bridge_head=bridge_head,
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
