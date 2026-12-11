#!/usr/bin/env python3
"""Alignment test: does a rendered tile land exactly where the game draws its ground tile?

	grf-pipeline/verify/alignment.py

Renders verify/plate (a flat plate exactly covering one tile) through the pipeline's render and post
stages, with the offset calibration in pipeline/defaults.json, and compares the 8bpp sprite, placed by its
offsets, with OpenGFX's flat grass tile placed by its own. Prints the overlap at the offsets as given and
at nearby shifts, and how far apart the two shapes' centres are; fails unless they match to a quarter of a
pixel. If it fails, it suggests an offset_calibration for pipeline/defaults.json (normal-zoom pixels).

Also checks that the 32bpp sprites at 2x and 4x cover the same place as at 1x, scaled.
"""

import json
import os
import subprocess
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import build  # noqa: E402
import ogfx_ref  # noqa: E402

OUT = os.path.join(ROOT, 'out', 'align')


def placed(mask, xofs, yofs, size=160):
	"""The mask on a size x size screen grid whose centre is the tile's north corner."""
	g = np.zeros((size, size), bool)
	h, w = mask.shape
	g[size // 2 + yofs:size // 2 + yofs + h, size // 2 + xofs:size // 2 + xofs + w] = mask
	return g


def iou(a, b):
	return (a & b).sum() / max((a | b).sum(), 1)


def main():
	spec, spath = build.merged_spec(os.path.join(HERE, 'plate'))
	rdir, gdir = os.path.join(OUT, 'renders'), os.path.join(OUT, 'gfx')
	build.run([build.BLENDER, '-b', '--factory-startup', '--python', os.path.join(ROOT, 'pipeline', 'render.py'), '--', spath, rdir])
	build.run([sys.executable, os.path.join(ROOT, 'pipeline', 'post.py'), spath, rdir, gdir])
	sp = json.load(open(os.path.join(gdir, 'plate_sprites.json')))

	s = sp['sprites']['8bpp_1'][0]
	ours = np.array(Image.open(os.path.join(gdir, sp['files']['8bpp_1'])))[s['y']:s['y'] + s['h'], s['x']:s['x'] + s['w']] != 0
	ref, rx, ry = ogfx_ref.sprite(ogfx_ref.FLAT_GRASS)
	want = placed(ref != 0, rx, ry)
	scores = {(dx, dy): iou(placed(ours, s['xofs'] + dx, s['yofs'] + dy), want) for dx in range(-3, 4) for dy in range(-3, 4)}
	best = max(scores, key=scores.get)
	print(f'8bpp plate {s["w"]}x{s["h"]} at ({s["xofs"]}, {s["yofs"]}); OpenGFX flat tile {ref.shape[1]}x{ref.shape[0]} at ({rx}, {ry})')
	print(f'overlap as placed: {scores[(0, 0)]:.3f}; best {scores[best]:.3f} with a shift of {best}')
	# Overlap alone cannot see a one-pixel shift of a shape inside a slightly wider one: compare centres too.
	ys, xs = np.nonzero(placed(ours, s['xofs'], s['yofs']))
	wy, wx = np.nonzero(want)
	d = (xs.mean() - wx.mean(), ys.mean() - wy.mean())
	print(f'centre offset from the game tile: ({d[0]:+.2f}, {d[1]:+.2f}) px')
	ok = best == (0, 0) and scores[(0, 0)] > 0.97 and abs(d[0]) <= 0.25 and abs(d[1]) <= 0.25

	# The 32bpp zooms must agree with each other: each one's coverage, scaled to 1x, on the same spot.
	cover = {}
	for z in (1, 2, 4):
		t = sp['sprites'][f'32bpp_{z}'][0]
		a = np.array(Image.open(os.path.join(gdir, sp['files'][f'32bpp_{z}'])).convert('RGBA'))[t['y']:t['y'] + t['h'], t['x']:t['x'] + t['w'], 3] > 127
		g = placed(a, t['xofs'], t['yofs'], size=160 * z)
		cover[z] = g.reshape(160, z, 160, z).mean((1, 3)) > 0.5
	for z in (2, 4):
		score = iou(cover[z], cover[1])
		print(f'32bpp {z}x coverage vs 1x: {score:.3f}')
		ok = ok and score > 0.9
	if not ok:
		cal = spec.get('offset_calibration', [0, 0])
		print(f'FAIL: try "offset_calibration": [{cal[0] - d[0]:g}, {cal[1] - d[1]:g}] in pipeline/defaults.json')
		sys.exit(1)
	print('PASS')


if __name__ == '__main__':
	main()
