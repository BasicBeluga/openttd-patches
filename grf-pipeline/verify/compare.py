#!/usr/bin/env python3
"""Reference sheet: the pipeline's sprites next to OpenGFX's, on grass, for judging the house style.

	grf-pipeline/verify/compare.py [-o sheet.png] [--colour red]     (after build.py)

Top row: OpenGFX sprites (a few houses, the lighthouse, the transmitter). Next rows: every pipeline asset
in every view, 8bpp, with the company colour recoloured as the game would for --colour; then the same in
32bpp. Each sprite is drawn on OpenGFX's flat grass tile by its own offsets, as the game places it, with its
ground shadow if it has one, and the sheet is magnified 3x with no smoothing.
"""

import argparse
import glob
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ogfx_ref  # noqa: E402
from ogfx_ref import ttdpal  # noqa: E402

GFX = os.path.join(HERE, '..', 'out', 'gfx')
REFERENCES = [(1452, 'house'), (1460, 'house'), (1440, 'house'), (2602, 'lighthouse'), (2601, 'transmitter')]
CELL_H, NORTH_Y = 160, 88      # one view per cell, as wide as its footprint; the north tile's north corner at NORTH_Y
SCALE = 3


def remap_cc(idx, colour):
	lut = np.arange(256, dtype=np.uint8)
	lut[0xC6:0xCE] = ttdpal.COMPANY_COLOUR_RAMPS[colour]
	return lut[idx]


def adjust_brightness(colour, brightness):
	"""The game's ReallyAdjustBrightness (src/palette.cpp): scale by brightness / 128, and spread what
	overflows a channel half into the others, towards white."""
	c = np.floor(colour * brightness[..., None] / 128)
	ob = np.floor(np.maximum(c - 255, 0).sum(-1, keepdims=True) / 2)
	return np.where(c >= 255, 255, np.minimum(c + np.floor(ob * (255 - c) / 256), 255))


def darken(rgb, cover):
	"""The game's transparent recolour, roughly: three quarters of the brightness where covered."""
	return np.where(cover[..., None], rgb * 0.75, rgb)


class Cell:
	"""One view of an object on grass: footprint (vx, vy) tiles, sprites placed from a tile's north corner."""

	def __init__(self, footprint=(1, 1)):
		vx, vy = footprint
		self.w = 32 * (vx + vy) + 16
		self.nx = 8 + 32 * vx            # the north tile's north corner
		self.rgb = np.zeros((CELL_H, self.w, 3))
		self.rgb[:] = (40, 40, 40)
		self.at = (0, 0)
		g, gx, gy = ogfx_ref.sprite(ogfx_ref.FLAT_GRASS)
		for tx in range(vx):
			for ty in range(vy):
				self.at = (tx, ty)
				self.blit_index(g, gx, gy)
		self.at = (0, 0)

	def _box(self, h, w, xofs, yofs):
		tx, ty = self.at
		x0, y0 = self.nx + 32 * (ty - tx) + xofs, NORTH_Y + 16 * (tx + ty) + yofs
		return slice(y0, y0 + h), slice(x0, x0 + w)

	def blit_index(self, idx, xofs, yofs):
		ys, xs = self._box(*idx.shape, xofs, yofs)
		m = idx != 0
		self.rgb[ys, xs][m] = ttdpal.PALETTE[idx][m]

	def blit_rgba(self, rgba, xofs, yofs):
		ys, xs = self._box(*rgba.shape[:2], xofs, yofs)
		a = rgba[..., 3:] / 255.0
		self.rgb[ys, xs] = self.rgb[ys, xs] * (1 - a) + rgba[..., :3] * a

	def shadow(self, cover, xofs, yofs, strength=None):
		ys, xs = self._box(*(cover if strength is None else strength).shape, xofs, yofs)
		if strength is None:
			self.rgb[ys, xs] = darken(self.rgb[ys, xs], cover)
		else:   # 32bpp: darkened by alpha/1024, as the 32bpp blitters do
			self.rgb[ys, xs] = self.rgb[ys, xs] * (1 - strength[..., None] / 1024)


def cut(sheet, s):
	return sheet[s['y']:s['y'] + s['h'], s['x']:s['x'] + s['w']]


def asset_cells(sp, colour, depth):
	files = {k: np.array(Image.open(os.path.join(GFX, f)).convert('RGBA' if '32' in k and 'shadow8' not in k else 'P')) for k, f in sp['files'].items() if k.endswith('_1')}
	masks = np.array(Image.open(os.path.join(GFX, sp['files']['mask_1'])))
	cells = []
	n_views, per_view = sp.get('views', 4), sp.get('tiles_per_view', 1)
	for v in range(n_views):
		# Frame 0; the view's tiles back to front (shadows first, as the game draws ground first).
		fx, fy = sp.get('footprint', [1, 1])
		vx, vy = (fx, fy) if v % 2 == 0 else (fy, fx)
		mine = [i for i in range(v * per_view, (v + 1) * per_view)
			if (lambda t: t[0] < vx and t[1] < vy)(sp['sprites']['8bpp_1'][i].get('tile', [0, 0]))]
		mine.sort(key=lambda i: sum(sp['sprites']['8bpp_1'][i].get('tile', [0, 0])))
		c = Cell((vx, vy))
		for i in mine:
			c.at = tuple(sp['sprites']['8bpp_1'][i].get('tile', [0, 0]))
			draw_shadow(c, sp, files, i, depth)
		for i in mine:
			c.at = tuple(sp['sprites']['8bpp_1'][i].get('tile', [0, 0]))
			draw_sprite(c, sp, files, masks, i, colour, depth)
		cells.append(c)
	return cells


def draw_shadow(c, sp, files, i, depth):
	if sp.get('shadow'):
		if depth == 8:
			sh = sp['sprites']['shadow8_1'][i]
			c.shadow(cut(files['shadow8_1'], sh) != 0, sh['xofs'], sh['yofs'])
		else:
			sh = sp['sprites']['shadow32_1'][i]
			c.shadow(None, sh['xofs'], sh['yofs'], cut(files['shadow32_1'], sh)[..., 3].astype(float))


def draw_sprite(c, sp, files, masks, i, colour, depth):
	s = sp['sprites']['8bpp_1'][i]
	if depth == 8:
		c.blit_index(remap_cc(cut(files['8bpp_1'], s), colour), s['xofs'], s['yofs'])
	else:
		t = sp['sprites']['32bpp_1'][i]
		rgba = cut(files['32bpp_1'], t).astype(float)
		m = cut(masks, t)
		# Masked pixels: the owner's colour for the mask entry, times brightness / 128.
		sel = m != 0
		pal = ttdpal.PALETTE[remap_cc(m, colour)].astype(float)
		bright = rgba[..., :3].max(-1)
		rgba[..., :3] = np.where(sel[..., None], adjust_brightness(pal, bright), rgba[..., :3])
		c.blit_rgba(rgba, t['xofs'], t['yofs'])


def main():
	ap = argparse.ArgumentParser()
	ap.add_argument('-o', default=os.path.join(HERE, '..', 'docs', 'reference_sheet.png'))
	ap.add_argument('--colour', default='red', choices=sorted(ttdpal.COMPANY_COLOUR_RAMPS))
	args = ap.parse_args()
	rows = []
	ref = []
	for sid, _ in REFERENCES:
		c = Cell()
		idx, x, y = ogfx_ref.sprite(sid)
		c.blit_index(idx, x, y)
		ref.append(c)
	rows.append(('OpenGFX', ref))
	for f in sorted(glob.glob(os.path.join(GFX, '*_sprites.json'))):
		sp = json.load(open(f))
		rows.append((f'{sp["asset"]} 8bpp', asset_cells(sp, args.colour, 8)))
		rows.append((f'{sp["asset"]} 32bpp', asset_cells(sp, args.colour, 32)))
	label_w = 110
	img = Image.new('RGB', (label_w + max(sum(c.w for c in r[1]) for r in rows) * SCALE, len(rows) * CELL_H * SCALE), (40, 40, 40))
	d = ImageDraw.Draw(img)
	for r, (label, cells) in enumerate(rows):
		d.text((6, r * CELL_H * SCALE + CELL_H * SCALE // 2), label, fill=(230, 230, 230))
		x = label_w
		for c in cells:
			tile = Image.fromarray(np.uint8(np.clip(c.rgb, 0, 255))).resize((c.w * SCALE, CELL_H * SCALE), Image.NEAREST)
			img.paste(tile, (x, r * CELL_H * SCALE))
			x += c.w * SCALE
	img.save(args.o)
	print('wrote', os.path.abspath(args.o))


if __name__ == '__main__':
	main()
