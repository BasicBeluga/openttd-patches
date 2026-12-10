"""Post stage: turn the renders into game sprites.

	python3 post.py <merged asset.json> <render dir> <gfx dir>

From each view's 4x renders it makes:
	32bpp RGBA at 4x, 2x and 1x zoom, each with an 8bpp mask that marks the company-coloured pixels
	8bpp at 1x zoom: alpha cut to on/off, each pixel drawn from a palette ramp, outline darkened
	and, for assets with a ground shadow, the shadow at the same zooms (alpha only, see below)

and writes them as one sheet per kind (views side by side) plus <id>_sprites.json: each sprite's
rectangle in its sheet and its offset from the tile's north corner, which is what nml needs.

Palette ramps (8bpp): each material lists the ramps it may use. A pixel takes the ramp whose colours come
nearest its unlit colour (the albedo pass: so a textured surface's wood and iron go to different ramps),
then in that ramp the entry nearest its rendered lightness, so the 8bpp and 32bpp sprites look alike.

Company colours: the palette's entries only stand in for the owner's colour, so a company-coloured pixel is
placed by its light level instead (rendered luminance / unlit luminance; 1 = lit as brightly as its own
colour): levels from shade_lo to shade_hi are spread evenly, in cube root as eyes see lightness, over the
whole ramp. In 32bpp the mask holds one fixed entry (cc_32bpp_entry) and the RGB a grey brightness does the
shading, so the colour stays one hue and the gradient smooth.

Shadows: the game draws them with the transparent recolour, which darkens what is underneath (by at most a
quarter) wherever the sprite has a pixel; in 32bpp by its alpha. So the shadow sprite is just coverage.
"""

import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ttdpal  # noqa: E402

ZOOMS = {4: 'ZOOM_LEVEL_IN_4X', 2: 'ZOOM_LEVEL_IN_2X', 1: 'ZOOM_LEVEL_NORMAL'}
RECOLOUR_RAMPS = ('cc1', 'cc2')


def load(path):
	return np.asarray(Image.open(path).convert('RGBA'), dtype=np.float64) / 255.0


def decode_ids(img, colours):
	"""Material slot per pixel (-1 = background, -2 = a material the spec does not know)."""
	cols = np.array(colours + [(1, 1, 1)])
	d = ((img[..., None, :3] - cols) ** 2).sum(-1)
	slot = d.argmin(-1)
	slot = np.where(slot == len(colours), -2, slot)
	return np.where(img[..., 3] > 0.5, slot, -1)


def box(img, b):
	"""Premultiplied b x b box filter: (straight RGB, alpha)."""
	h, w = img.shape[0] // b, img.shape[1] // b
	blk = img[:h * b, :w * b].reshape(h, b, w, b, img.shape[2])
	a = blk[..., 3].mean((1, 3))
	rgb = (blk[..., :3] * blk[..., 3:]).sum((1, 3)) / np.maximum(blk[..., 3].sum((1, 3)), 1e-9)[..., None]
	return rgb, a


def majority(ids, b):
	"""Each b x b block's most common material."""
	h, w = ids.shape[0] // b, ids.shape[1] // b
	ib = ids[:h * b, :w * b].reshape(h, b, w, b).transpose(0, 2, 1, 3).reshape(h, w, b * b)
	slots = np.full((h, w), -1)
	best = np.zeros((h, w))
	for s in np.unique(ib):
		if s == -1:
			continue
		n = (ib == s).sum(-1)
		take = n > best
		slots[take], best[take] = s, n[take]
	return slots


def edge_of(opaque):
	pad = np.pad(opaque, 1)
	return opaque & ~(pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:])


class Shader:
	"""Puts each material's pixels onto palette ramps."""

	def __init__(self, spec):
		sh = spec['shading']
		self.lo, self.hi = np.cbrt(sh['shade_lo']), np.cbrt(sh['shade_hi'])
		self.outline = sh.get('outline_steps', 1)
		self.cc_entry = sh.get('cc_32bpp_entry', 4)
		self.mats = []
		for name, m in spec['materials'].items():
			names = [m['ramp']] if 'ramp' in m else m.get('ramps', [])
			ramps = []
			for r in names:
				idx = ttdpal.RAMPS[r]
				if len(names) == 1 and 'ramp_range' in m:
					idx = idx[m['ramp_range'][0]:m['ramp_range'][1]]
				idx = np.array(idx)
				ramps.append({'name': r, 'idx': idx, 'lab': ttdpal.lab(ttdpal.PALETTE[idx] / 255.0)})
			recolour = len(names) == 1 and names[0] in RECOLOUR_RAMPS
			if any(r in RECOLOUR_RAMPS for r in names) and not recolour:
				sys.exit(f'material {name}: a company colour ramp has to be the only ramp')
			self.mats.append({'name': name, 'ramps': ramps, 'recolour': recolour})

	def level(self, rgb, albedo):
		"""Light level: rendered luminance over unlit luminance."""
		return ttdpal.luminance(rgb) / np.maximum(ttdpal.luminance(albedo), 1e-3)

	def position(self, n, level):
		"""Continuous position along an n-entry ramp for light levels, 0 = darkest entry."""
		t = np.clip((np.cbrt(level) - self.lo) / (self.hi - self.lo), 0, 1)
		return t * (n - 1)

	def level_of(self, n, pos):
		"""Inverse of position()."""
		return (self.lo + pos / (n - 1) * (self.hi - self.lo)) ** 3

	def pick_ramp(self, m, albedo):
		"""Per pixel, the index (into m['ramps']) of the ramp with a colour nearest the unlit colour.
		Lightness counts half: a ramp spans light and dark, what tells ramps apart is hue."""
		if len(m['ramps']) == 1:
			return np.zeros(len(albedo), int)
		lab = ttdpal.lab(albedo) * np.array([0.5, 1, 1])
		d = np.stack([(((lab[:, None, :] - r['lab'] * np.array([0.5, 1, 1])) ** 2).sum(-1)).min(-1) for r in m['ramps']], -1)
		return d.argmin(-1)

	def to_8bpp(self, rgb, albedo, slots, opaque):
		out = np.zeros(slots.shape, np.uint8)
		# Outline: opaque pixels next to transparent ones are drawn a step darker, as drawn sprites are.
		edge = edge_of(opaque)
		for s, m in enumerate(self.mats):
			sel = opaque & (slots == s)
			if not sel.any():
				continue
			if not m['ramps']:
				out[sel] = ttdpal.nearest_index(rgb[sel])
				continue
			px_rgb, px_alb, px_edge = rgb[sel], albedo[sel], edge[sel]
			res = np.zeros(len(px_rgb), np.uint8)
			which = self.pick_ramp(m, px_alb)
			for k, r in enumerate(m['ramps']):
				w = which == k
				if not w.any():
					continue
				n = len(r['idx'])
				if m['recolour']:
					pos = np.rint(self.position(n, self.level(px_rgb[w], px_alb[w]))).astype(int)
				else:
					pos = np.abs(np.cbrt(ttdpal.luminance(px_rgb[w]))[:, None] - np.cbrt(ttdpal.PAL_LUM[r['idx']])).argmin(-1)
				pos = np.clip(pos - self.outline * px_edge[w], 0, n - 1)
				res[w] = r['idx'][pos]
			out[sel] = res
		sel = opaque & (slots < 0)
		if sel.any():
			out[sel] = ttdpal.nearest_index(rgb[sel])
		return out

	def to_32bpp(self, rgb, albedo, alpha, slots):
		"""(RGBA uint8, mask uint8). Company-coloured pixels: the mask holds the ramp entry the game will
		recolour, and the RGB holds a grey brightness (128 = as the palette colour) for the rest of the
		shading, which is how the game's 32bpp blitters read a masked pixel."""
		rgba = np.dstack([rgb, alpha])
		mask = np.zeros(slots.shape, np.uint8)
		for s, m in enumerate(self.mats):
			sel = (slots == s) & (alpha > 0)
			if not m['recolour'] or not sel.any():
				continue
			r = m['ramps'][0]
			n = len(r['idx'])
			level = self.level(rgb[sel], albedo[sel])
			pos = self.position(n, level)
			# One mask entry for every pixel: the company ramps change hue along their length (orange runs
			# into yellow and cream), and a brightness cannot undo a hue step, so in 32bpp each pixel takes the
			# owner's colour at the same entry and the brightness does all the shading. The game draws
			# (that colour) * brightness / 128, in sRGB: aim it at the owner's ramp interpolated at the
			# pixel's position. The owner could have any of the 16 company colours, so take the brightness
			# that is off by the least across all of them (geometric mean). Past the ends, carry on with the
			# light level.
			entry = self.cc_entry
			mask[sel] = r['idx'][entry]
			extend = np.where((pos <= 0) | (pos >= n - 1), np.cbrt(level / self.level_of(n, np.clip(pos, 0, n - 1))), 1.0)
			logs = []
			for ramp in (ttdpal.COMPANY_COLOUR_RAMPS.values() if n == 8 else [r['idx']]):
				luma = ttdpal.PALETTE[list(ramp)].astype(np.float64) @ [0.299, 0.587, 0.114]
				want = np.interp(pos, np.arange(n), luma) * extend
				logs.append(np.log(want / luma[entry]))
			v = np.clip(128 * np.exp(np.mean(logs, 0)), 8, 255) / 255.0
			rgba[sel, :3] = v[:, None]
		return np.uint8(np.rint(np.clip(rgba, 0, 1) * 255)), mask


def crop(cover):
	ys, xs = np.nonzero(cover)
	if len(xs) == 0:
		return 0, 0, 1, 1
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
	img = Image.frombytes('P', (a.shape[1], a.shape[0]), np.ascontiguousarray(a).tobytes())
	img.putpalette(ttdpal.PALETTE.flatten().tolist())
	return img


def main():
	spec_path, rdir, gdir = sys.argv[1:4]
	spec = json.load(open(spec_path))
	meta = json.load(open(os.path.join(rdir, 'meta.json')))
	os.makedirs(gdir, exist_ok=True)
	shader = Shader(spec)
	rz = meta['zoom']
	asset = spec['id']
	shadows = bool(spec.get('ground_shadow'))
	kinds = [('8bpp', 1, 'P')] + [(k, z, mode) for z in ZOOMS for k, mode in (('32bpp', 'RGBA'), ('mask', 'P'))]
	if shadows:
		kinds += [('shadow8', 1, 'P')] + [('shadow32', z, 'RGBA') for z in ZOOMS]
	sheets = {(k, z): Sheet(mode) for k, z, mode in kinds}
	sprites = {f'{k}_{z}': [] for k, z, _ in kinds if k != 'mask'}

	def put(kind, z, arr, cover, north, view, also=None):
		x0, y0, x1, y1 = crop(cover)
		px = sheets[(kind, z)].add(arr[y0:y1, x0:x1])
		if also:
			sheets[(also[0], z)].add(also[1][y0:y1, x0:x1])
		sprites[f'{kind}_{z}'].append({'view': view, 'x': px, 'y': 0, 'w': int(x1 - x0), 'h': int(y1 - y0),
			'xofs': int(x0 - north[0]), 'yofs': int(y0 - north[1])})

	for v in meta['views']:
		beauty = load(os.path.join(rdir, v['beauty']))
		albedo = load(os.path.join(rdir, v['albedo']))
		ids = decode_ids(load(os.path.join(rdir, v['id'])), [tuple(c) for c in meta['id_colours'][:len(spec['materials'])]])
		shadow = load(os.path.join(rdir, v['shadow'])) if shadows else None
		for z in ZOOMS:
			b = rz // z
			rgb, a = box(beauty, b)
			alb, _ = box(albedo, b)
			slots = majority(ids, b)
			north = (v['north'][0] / b, v['north'][1] / b)
			rgba, mask = shader.to_32bpp(rgb, alb, a, slots)
			put('32bpp', z, rgba, rgba[..., 3] > 0, north, v['view'], also=('mask', mask))
			if z == 1:
				opaque = a >= 0.5
				put('8bpp', 1, shader.to_8bpp(rgb, alb, slots, opaque), opaque, north, v['view'])
			if shadows:
				_, sa = box(shadow, b)
				sa = np.where(sa > 0.03, sa, 0)
				s32 = np.zeros(sa.shape + (4,), np.uint8)
				s32[..., 3] = np.uint8(np.rint(sa * 255))
				put('shadow32', z, s32, sa > 0, north, v['view'])
				if z == 1:
					cover = sa >= spec['shadow']['cutoff_8bpp']
					put('shadow8', 1, np.where(cover, 1, 0).astype(np.uint8), cover, north, v['view'])
	files = {}
	for (kind, z), sh in sheets.items():
		name = f'{asset}_{kind}_{z}x.png'
		sh.save(os.path.join(gdir, name))
		files[f'{kind}_{z}'] = name
	json.dump({'asset': asset, 'files': files, 'sprites': sprites, 'zooms': ZOOMS, 'shadow': shadows},
		open(os.path.join(gdir, f'{asset}_sprites.json'), 'w'), indent=1)
	print('POST_OK', gdir)


if __name__ == '__main__':
	main()
