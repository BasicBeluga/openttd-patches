"""Post stage: turn the renders into game sprites.

	python3 post.py <merged asset.json> <render dir> <gfx dir>

From each view's 4x renders it makes:
	32bpp RGBA at 4x, 2x and 1x zoom, each with an 8bpp mask that marks the company-coloured pixels
	8bpp at 1x zoom: alpha cut to on/off, each material's shading put onto its palette ramp, outline darkened

and writes them as one sheet per kind (views side by side) plus sprites.json: each sprite's rectangle
in its sheet and its offset from the tile's north corner, which is what nml needs.

Shading onto a ramp: a fixed-colour material takes, per pixel, the ramp entry closest in lightness to the
render, so the 8bpp and 32bpp sprites look alike. A company-colour material's palette entries only stand in
for the owner's colour, so its pixels are placed by light level instead (rendered luminance / the material's
own luminance: 1 = lit as brightly as its colour): levels from shade_lo to shade_hi are spread evenly, in
cube root as eyes see lightness, over the whole ramp.
"""

import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ttdpal  # noqa: E402

ZOOMS = {4: 'ZOOM_LEVEL_IN_4X', 2: 'ZOOM_LEVEL_IN_2X', 1: 'ZOOM_LEVEL_NORMAL'}


def load(path):
	return np.asarray(Image.open(path).convert('RGBA'), dtype=np.float64) / 255.0


def decode_ids(img, colours):
	"""Material slot per pixel (-1 = background, -2 = a material the spec does not know)."""
	cols = np.array(colours + [(1, 1, 1)])
	d = ((img[..., None, :3] - cols) ** 2).sum(-1)
	slot = d.argmin(-1)
	slot = np.where(slot == len(colours), -2, slot)
	return np.where(img[..., 3] > 0.5, slot, -1)


def downsample(beauty, ids, b):
	"""Box-filter beauty (premultiplied) and take each block's most common material, by b x b blocks."""
	h, w = beauty.shape[0] // b, beauty.shape[1] // b
	blk = beauty[:h * b, :w * b].reshape(h, b, w, b, 4)
	a = blk[..., 3].mean((1, 3))
	rgb = (blk[..., :3] * blk[..., 3:]).sum((1, 3)) / np.maximum(blk[..., 3].sum((1, 3)), 1e-9)[..., None]
	ib = ids[:h * b, :w * b].reshape(h, b, w, b).transpose(0, 2, 1, 3).reshape(h, w, b * b)
	slots = np.full((h, w), -1)
	best = np.zeros((h, w))
	for s in np.unique(ib):
		if s == -1:
			continue
		n = (ib == s).sum(-1)
		take = n > best
		slots[take], best[take] = s, n[take]
	return rgb, a, slots


class Shader:
	"""Puts a material's pixels onto its ramp."""

	def __init__(self, spec):
		sh = spec['shading']
		self.lo, self.hi = np.cbrt(sh['shade_lo']), np.cbrt(sh['shade_hi'])
		self.outline = sh.get('outline_steps', 1)
		self.mats = []
		for name, m in spec['materials'].items():
			ramp = m.get('ramp')
			idx = ttdpal.RAMPS[ramp] if ramp else None
			if idx and 'ramp_range' in m:
				idx = idx[m['ramp_range'][0]:m['ramp_range'][1]]
			alb = np.array(m.get('colour', (0.5, 0.5, 0.5)))  # Blender colours are linear already
			self.mats.append({'name': name, 'ramp': ramp, 'idx': np.array(idx) if idx else None,
				'albedo_lum': float(alb @ [0.2126, 0.7152, 0.0722]), 'recolour': ramp in ('cc1', 'cc2')})

	def position(self, m, rgb):
		"""Continuous position along the material's ramp, 0 = darkest entry."""
		level = ttdpal.luminance(rgb) / max(m['albedo_lum'], 1e-6)
		t = np.clip((np.cbrt(level) - self.lo) / (self.hi - self.lo), 0, 1)
		return t * (len(m['idx']) - 1)

	def level_of(self, m, pos):
		"""Inverse of position(): the light level an entry stands for."""
		t = pos / (len(m['idx']) - 1)
		return (self.lo + t * (self.hi - self.lo)) ** 3

	def to_8bpp(self, rgb, slots, opaque):
		out = np.zeros(slots.shape, np.uint8)
		# Outline: opaque pixels next to transparent ones are drawn a step darker, as drawn sprites are.
		pad = np.pad(opaque, 1)
		edge = opaque & ~(pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:])
		for s, m in enumerate(self.mats):
			sel = opaque & (slots == s)
			if not sel.any():
				continue
			if m['idx'] is None:
				out[sel] = ttdpal.nearest_index(rgb[sel])
				continue
			if m['recolour']:
				# The palette's company-colour entries are stand-ins for whatever colour the owner has, so
				# spread the light levels over the whole ramp.
				pos = np.rint(self.position(m, rgb[sel])).astype(int)
			else:
				# A fixed colour: the entry whose lightness is nearest the render's, so 8bpp and 32bpp agree.
				pos = np.abs(np.cbrt(ttdpal.luminance(rgb[sel]))[:, None] - np.cbrt(ttdpal.PAL_LUM[m['idx']])).argmin(-1)
			pos = pos - self.outline * edge[sel]
			out[sel] = m['idx'][np.clip(pos, 0, len(m['idx']) - 1)]
		sel = opaque & (slots < 0)
		if sel.any():
			out[sel] = ttdpal.nearest_index(rgb[sel])
		return out

	def to_32bpp(self, rgb, alpha, slots):
		"""(RGBA uint8, mask uint8). Company-coloured pixels: the mask holds the ramp entry the game will
		recolour, and the RGB holds a grey brightness (128 = as the palette colour) for the rest of the
		shading, which is how the game's 32bpp blitters read a masked pixel."""
		rgba = np.dstack([rgb, alpha])
		mask = np.zeros(slots.shape, np.uint8)
		for s, m in enumerate(self.mats):
			sel = (slots == s) & (alpha > 0)
			if not m['recolour'] or not sel.any():
				continue
			pos = self.position(m, rgb[sel])
			entry = np.rint(pos).astype(int)
			mask[sel] = m['idx'][entry]
			# The game draws (palette colour of the entry) * brightness / 128, in sRGB. Aim that at the
			# ramp's own colours interpolated at the exact position, so neighbouring pixels that round to
			# different entries still meet without a step. Past the ends, carry on with the light level.
			luma = ttdpal.PALETTE[m['idx']].astype(np.float64) @ [0.299, 0.587, 0.114]
			want = np.interp(pos, np.arange(len(luma)), luma)
			level = ttdpal.luminance(rgb[sel]) / max(m['albedo_lum'], 1e-6)
			ends = self.level_of(m, np.clip(pos, 0, len(luma) - 1))
			want = want * np.where((pos <= 0) | (pos >= len(luma) - 1), np.cbrt(level / ends), 1.0)
			v = np.clip(128 * want / luma[entry], 32, 255) / 255.0
			rgba[sel, :3] = v[:, None]
		return np.uint8(np.rint(np.clip(rgba, 0, 1) * 255)), mask


def crop(alpha):
	ys, xs = np.nonzero(alpha)
	return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


class Sheet:
	"""Sprites laid out left to right in one image."""

	def __init__(self, mode):
		self.mode, self.items = mode, []

	def add(self, arr):
		x = sum(a.shape[1] + 2 for a in self.items)
		self.items.append(arr)
		return x

	def save(self, path):
		w = sum(a.shape[1] + 2 for a in self.items)
		h = max(a.shape[0] for a in self.items)
		if self.mode == 'P':
			img = Image.new('P', (w, h), 0)
			img.putpalette(ttdpal.PALETTE.flatten().tolist())
		else:
			img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
		x = 0
		for a in self.items:
			img.paste(Image.fromarray(a, 'RGBA') if self.mode == 'RGBA' else _pimg(a), (x, 0))
			x += a.shape[1] + 2
		img.save(path)


def _pimg(a):
	img = Image.frombytes('P', (a.shape[1], a.shape[0]), a.tobytes())
	img.putpalette(ttdpal.PALETTE.flatten().tolist())
	return img


def main():
	spec_path, rdir, gdir = sys.argv[1:4]
	spec = json.load(open(spec_path))
	meta = json.load(open(os.path.join(rdir, 'meta.json')))
	os.makedirs(gdir, exist_ok=True)
	shader = Shader(spec)
	rz = meta['zoom']
	cal = spec.get('offset_calibration', [0, 0])
	asset = spec['id']
	sheets = {('8bpp', 1): Sheet('P')}
	for z in ZOOMS:
		sheets[('32bpp', z)] = Sheet('RGBA')
		sheets[('mask', z)] = Sheet('P')
	sprites = {k: [] for k in ['8bpp_1'] + [f'32bpp_{z}' for z in ZOOMS]}
	for v in meta['views']:
		beauty = load(os.path.join(rdir, v['beauty']))
		ids = decode_ids(load(os.path.join(rdir, v['id'])), [tuple(c) for c in meta['id_colours'][:len(spec['materials'])]])
		for z in ZOOMS:
			b = rz // z
			rgb, a, slots = downsample(beauty, ids, b)
			nx, ny = v['north'][0] / b, v['north'][1] / b
			rgba, mask = shader.to_32bpp(rgb, a, slots)
			x0, y0, x1, y1 = crop(rgba[..., 3] > 0)
			off = (int(x0 - nx + cal[0] * z), int(y0 - ny + cal[1] * z))
			px = sheets[('32bpp', z)].add(rgba[y0:y1, x0:x1])
			sheets[('mask', z)].add(mask[y0:y1, x0:x1])
			sprites[f'32bpp_{z}'].append({'view': v['view'], 'x': px, 'y': 0, 'w': int(x1 - x0), 'h': int(y1 - y0), 'xofs': off[0], 'yofs': off[1]})
			if z == 1:
				opaque = a >= 0.5
				pal = shader.to_8bpp(rgb, slots, opaque)
				x0, y0, x1, y1 = crop(opaque)
				off = (int(x0 - nx + cal[0]), int(y0 - ny + cal[1]))
				px = sheets[('8bpp', 1)].add(pal[y0:y1, x0:x1])
				sprites['8bpp_1'].append({'view': v['view'], 'x': px, 'y': 0, 'w': int(x1 - x0), 'h': int(y1 - y0), 'xofs': off[0], 'yofs': off[1]})
	files = {}
	for (kind, z), sh in sheets.items():
		name = f'{asset}_{kind}_{z}x.png'
		sh.save(os.path.join(gdir, name))
		files[f'{kind}_{z}'] = name
	json.dump({'asset': asset, 'files': files, 'sprites': sprites, 'zooms': ZOOMS}, open(os.path.join(gdir, f'{asset}_sprites.json'), 'w'), indent=1)
	print('POST_OK', gdir)


if __name__ == '__main__':
	main()
