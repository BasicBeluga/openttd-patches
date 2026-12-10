"""OpenGFX sprites as references for the pipeline's checks (OpenGFX is GPL v2, like OpenTTD).

Reads sprite definitions from an OpenGFX source checkout with mqtt-test/models/ogfx.py. The checkout is
$OPENGFX if set, else grf-pipeline/verify/opengfx, cloned from GitHub the first time (and ignored by git).
"""

import os
import subprocess
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'mqtt-test', 'models'))
sys.path.insert(0, os.path.join(HERE, '..', 'pipeline'))
import ogfx  # noqa: E402
import ttdpal  # noqa: E402

FLAT_GRASS = 3981           # flat temperate grass, full growth
_sprites = None


def checkout():
	d = os.environ.get('OPENGFX') or os.path.join(HERE, 'opengfx')
	if not os.path.isdir(os.path.join(d, 'sprites')):
		subprocess.run(['git', 'clone', '-q', '--depth', '1', 'https://github.com/OpenTTD/OpenGFX', d], check=True)
	return d


def sprite(sid):
	"""(palette indices HxW uint8, xofs, yofs) for a base-set sprite; index 0 is transparent."""
	global _sprites
	d = checkout()
	if _sprites is None:
		_sprites = ogfx.load(d, 'ogfx1_base.pnml')
	s = _sprites[sid]
	im = Image.open(os.path.join(d, s.file))
	a = np.array(im)[s.y:s.y + s.h, s.x:s.x + s.w]
	if im.mode != 'P':
		raise SystemExit(f'{s.file} is not a palette image')
	# OpenGFX sheets have their own palette order for a few greys; map through RGB to the game's palette.
	pal = np.array(im.getpalette()[:768]).reshape(-1, 3)
	lut = np.array([ttdpal.PALETTE.tolist().index(list(c)) if list(c) in ttdpal.PALETTE.tolist() else i for i, c in enumerate(pal)], np.uint8)
	return lut[a], s.xoff, s.yoff
