"""Post stage: turn the renders into game sprites.

	python3 post.py <merged asset.json> <render dir> <gfx dir>

From each view's 4x renders it makes:
	32bpp RGBA at 4x, 2x and 1x zoom, each with an 8bpp mask that marks the company-coloured pixels
	8bpp at 1x zoom: alpha cut to on/off, each pixel drawn from a palette ramp, outline darkened
	and, for assets with a ground shadow, the shadow at the same zooms (alpha only, see below)

for every animation frame, and cuts each into one sprite per tile of the footprint (multi-tile assets: each
pixel goes whole to the tile under the surface it shows, from the tile pass). It writes one sheet per kind
(a row per frame) plus <id>_sprites.json: each sprite's rectangle in its sheet and its offset from its
tile's north corner, which is what nml needs, in the order frame, view, tile slot (relative_x +
relative_y * M; slots a turned view lacks hold empty sprites).

Glow (the emission pass): per material `glow` mode, glowing pixels keep their rendered colour (static) or
go on palette entries the game cycles (fire, blink, lighthouse), in 8bpp and in the 32bpp mask.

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


# Glowing surfaces (the emission pass): 'static' keeps the rendered colour; the others put the pixels on
# palette entries the game cycles, so they flicker or blink in 8bpp, and in 32bpp too with an animated
# blitter (the mask points at the cycled entry).
GLOW_INDICES = {
	'fire': list(range(0xE8, 0xEF)),   # oil refinery fire: seven oranges and yellows, flickering
	'blink': [0xF0],                   # radio tower light: red, on and off
	'lighthouse': [0xF1, 0xF2, 0xF3, 0xF4],  # one of four lit in turn: a running light
}


def apply_glow(spec, slots, emission, rgb, a, rgba, mask, p8):
	"""Repaint the glowing pixels (emission luminance over the material's glow_threshold)."""
	lum = ttdpal.luminance(emission)
	for s, (name, m) in enumerate(spec['materials'].items()):
		mode = m.get('glow', 'static')
		sel = (slots == s) & (a > 0) & (lum > m.get('glow_threshold', 0.05))
		if not sel.any():
			continue
		if mode == 'static':
			if p8 is not None:
				p8[sel & (p8 > 0)] = ttdpal.nearest_index(rgb[sel & (p8 > 0)])
			mask[sel] = 0
			continue
		idx = np.array(GLOW_INDICES[mode])
		# Brighter pixels to later (yellower) entries; for fire this also puts neighbours out of step.
		l = ttdpal.luminance(rgb[sel])
		t = (l - l.min()) / max(l.max() - l.min(), 1e-6)
		pick = idx[np.clip(np.rint(t * (len(idx) - 1)).astype(int), 0, len(idx) - 1)]
		mask[sel] = pick
		rgba[sel, :3] = 128          # brightness 128: the cycled colour as it is
		if p8 is not None:
			on = sel & (p8 > 0)
			p8[on] = pick[(p8 > 0)[sel]]


class Sheet:
	"""Sprites in rows (one per frame), each row left to right."""

	def __init__(self, mode):
		self.mode, self.rows = mode, []

	def add(self, arr, row):
		while len(self.rows) <= row:
			self.rows.append([])
		x = sum(a.shape[1] + 2 for a in self.rows[row])
		self.rows[row].append(arr)
		return x

	def row_y(self):
		ys, y = [], 0
		for r in self.rows:
			ys.append(y)
			y += max(a.shape[0] for a in r) + 2
		return ys, y

	def save(self, path):
		ys, h = self.row_y()
		w = max(sum(a.shape[1] + 2 for a in r) for r in self.rows)
		if self.mode == 'P':
			img = Image.new('P', (w, h), 0)
			img.putpalette(ttdpal.PALETTE.flatten().tolist())
		else:
			img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
		for r, y in zip(self.rows, ys):
			x = 0
			for a in r:
				img.paste(Image.fromarray(a, 'RGBA') if self.mode == 'RGBA' else _pimg(a), (x, y))
				x += a.shape[1] + 2
		img.save(path)


def _pimg(a):
	img = Image.frombytes('P', (a.shape[1], a.shape[0]), np.ascontiguousarray(a).tobytes())
	img.putpalette(ttdpal.PALETTE.flatten().tolist())
	return img


def ground_tiles(shape, north, zs, vx, vy, M):
	"""Per pixel, the tile of the ground point it shows (pixel centre, flat ground), clamped into the
	footprint: zs = pixels per normal-zoom pixel."""
	py, px = np.mgrid[0:shape[0], 0:shape[1]]
	sx = (px + 0.5 - north[0]) / zs
	sy = (py + 0.5 - north[1]) / zs
	gx = (sy / 16 - sx / 32) / 2
	gy = (sy / 16 + sx / 32) / 2
	tx = np.clip(np.floor(gx), 0, vx - 1).astype(int)
	ty = np.clip(np.floor(gy), 0, vy - 1).astype(int)
	return tx + ty * M


def main():
	spec_path, rdir, gdir = sys.argv[1:4]
	spec = json.load(open(spec_path))
	meta = json.load(open(os.path.join(rdir, 'meta.json')))
	os.makedirs(gdir, exist_ok=True)
	shader = Shader(spec)
	rz = meta['zoom']
	asset = spec['id']
	shadows = bool(spec.get('ground_shadow'))
	fx, fy = spec.get('footprint', [1, 1])
	M = max(fx, fy)
	T = M * M                         # sprite slots per view: relative_x + relative_y * M
	n_frames = meta.get('frames', 1)
	kinds = [('8bpp', 1, 'P')] + [(k, z, mode) for z in ZOOMS for k, mode in (('32bpp', 'RGBA'), ('mask', 'P'))]
	if shadows:
		kinds += [('shadow8', 1, 'P')] + [('shadow32', z, 'RGBA') for z in ZOOMS]
	sheets = {(k, z): Sheet(mode) for k, z, mode in kinds}
	sprites = {f'{k}_{z}': [] for k, z, _ in kinds if k != 'mask'}
	colours = [tuple(c) for c in meta['id_colours'][:len(spec['materials'])]]

	def put(kind, z, row, arr, cover, north, tag, also=None):
		x0, y0, x1, y1 = crop(cover)
		px = sheets[(kind, z)].add(arr[y0:y1, x0:x1], row)
		if also:
			sheets[(also[0], z)].add(also[1][y0:y1, x0:x1], row)
		sprites[f'{kind}_{z}'].append(dict(tag, x=px, row=row, w=int(x1 - x0), h=int(y1 - y0),
			xofs=int(x0 - north[0]), yofs=int(y0 - north[1])))

	def put_empty(kind, z, row, tag, masked=False):
		a = np.zeros((1, 1, 4) if sheets[(kind, z)].mode == 'RGBA' else (1, 1), np.uint8)
		put(kind, z, row, a, np.ones((1, 1), bool), (0, 0), tag,
			also=('mask', np.zeros((1, 1), np.uint8)) if masked else None)

	for k in range(n_frames):
		for v in meta['views']:
			files = v['frames'][k] if 'frames' in v else v
			path = lambda p: os.path.join(rdir, files[p])  # noqa: E731
			vx, vy = v.get('footprint', [1, 1])
			beauty, albedo = load(path('beauty')), load(path('albedo'))
			emission = load(path('emission')) if 'emission' in files else None
			ids = decode_ids(load(path('id')), colours)
			shadow = load(path('shadow')) if shadows else None
			# Tile under each surface (from the tile pass), clamped into the footprint: a part that
			# overhangs the edge stays with the tile it overhangs from.
			if T > 1:
				timg = load(path('tile'))
				tx = np.clip(np.floor(timg[..., 0] * 16), 0, vx - 1).astype(int)
				ty = np.clip(np.floor(timg[..., 1] * 16), 0, vy - 1).astype(int)
				tid = np.where(timg[..., 3] > 0, tx + ty * M, -1)
			else:
				tid = np.where(beauty[..., 3] > 0, 0, -1)
			slot_tiles = [(r % M, r // M) for r in range(T)]
			for z in ZOOMS:
				b = rz // z
				rgb, a = box(beauty, b)
				alb, _ = box(albedo, b)
				slots = majority(ids, b)
				# Every pixel goes whole to one tile (its most common one), so the tiles' sprites meet
				# without a seam; pixels the tile pass missed (soft edges) go by the ground under them.
				tiles = majority(tid, b)
				gt = ground_tiles(tiles.shape, (v['north'][0] / b, v['north'][1] / b), z, vx, vy, M)
				tiles = np.where(tiles < 0, gt, tiles)
				rgba, mask = shader.to_32bpp(rgb, alb, a, slots)
				p8 = None
				if z == 1:
					opaque = a >= 0.5
					p8 = shader.to_8bpp(rgb, alb, slots, opaque)   # outline drawn on the whole image
				if emission is not None:
					em, _ = box(emission, b)
					apply_glow(spec, slots, em, rgb, a, rgba, mask, p8)
				if shadows:
					_, sa = box(shadow, b)
					sa = np.where(sa > 0.03, sa, 0)
				for r, (rx, ry) in enumerate(slot_tiles):
					tag = {'frame': k, 'view': v['view'], 'tile': [rx, ry]}
					if rx >= vx or ry >= vy:
						put_empty('32bpp', z, k, tag, masked=True)
						if z == 1:
							put_empty('8bpp', 1, k, tag)
						if shadows:
							put_empty('shadow32', z, k, tag)
							if z == 1:
								put_empty('shadow8', 1, k, tag)
						continue
					# Offsets are from this tile's own north corner.
					north = ((v['north'][0] + rz * 32 * (ry - rx)) / b, (v['north'][1] + rz * 16 * (rx + ry)) / b)
					mine = tiles == r
					put('32bpp', z, k, rgba, (rgba[..., 3] > 0) & mine, north, tag,
						also=('mask', np.where(mine, mask, 0).astype(np.uint8)))
					if z == 1:
						cov = opaque & mine
						put('8bpp', 1, k, np.where(cov, p8, 0).astype(np.uint8), cov, north, tag)
					if shadows:
						smine = gt == r
						s32 = np.zeros(sa.shape + (4,), np.uint8)
						s32[..., 3] = np.uint8(np.rint(np.where(smine, sa, 0) * 255))
						put('shadow32', z, k, s32, (sa > 0) & smine, north, tag)
						if z == 1:
							cover = (sa >= spec['shadow']['cutoff_8bpp']) & smine
							put('shadow8', 1, k, np.where(cover, 1, 0).astype(np.uint8), cover, north, tag)
	files = {}
	for (kind, z), sh in sheets.items():
		name = f'{asset}_{kind}_{z}x.png'
		sh.save(os.path.join(gdir, name))
		files[f'{kind}_{z}'] = name
		if kind != 'mask':
			ys, _ = sh.row_y()
			for s in sprites[f'{kind}_{z}']:
				s['y'] = ys[s.pop('row')]
	json.dump({'asset': asset, 'files': files, 'sprites': sprites, 'zooms': ZOOMS, 'shadow': shadows,
		'frames': n_frames, 'views': len(meta['views']), 'footprint': [fx, fy], 'tile_stride': M,
		'tiles_per_view': T}, open(os.path.join(gdir, f'{asset}_sprites.json'), 'w'), indent=1)
	print('POST_OK', gdir)


if __name__ == '__main__':
	main()
