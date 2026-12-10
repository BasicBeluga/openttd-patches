"""The TTD (DOS) palette, and the shade ramps sprites are drawn from.

8bpp NewGRF sprites are palette indices. Hand-drawn TTD and OpenGFX sprites shade each surface with one
ramp of the palette: a run of indices that go from dark to light in one hue. Mapping a rendered surface's
brightness onto its material's ramp, rather than picking the nearest of all 256 colours, is what makes
a rendered sprite look like it belongs next to drawn ones (and is how company colours work at all: the
game recolours the indices C6-CD, so a surface must use exactly those to take its owner's colour).

Indices to keep out of static sprites:
  00       transparent
  C6-CD    company colour (only where the surface should take the owner's colour)
  50-57    second company colour (likewise, with 2CC objects / vehicles)
  D7-E2    unused (magenta in the palette)
  E3-FE    animated colours (water, lights, fire): they cycle in game
"""

import numpy as np
from nml import palette as _nmlpal

# The palette nml checks 8bpp PNGs against, so the PNGs we write match it byte for byte.
PALETTE = np.array(_nmlpal.raw_palette_data[0], dtype=np.uint8).reshape(256, 3)

# Ramps, dark to light, as palette indices.
RAMPS = {
	'grey':       list(range(0x01, 0x10)),
	'bluegrey':   list(range(0x10, 0x18)),
	'olive':      list(range(0x18, 0x20)),
	'sand':       list(range(0x20, 0x28)),
	'brown':      list(range(0x35, 0x3C)),
	'gold':       [0x3C, 0x3D, 0x3E, 0x3F, 0x40, 0x41, 0x42, 0x43, 0x44, 0x45],
	'rust':       list(range(0x46, 0x50)),
	'green':      list(range(0x58, 0x60)),
	'teal_green': list(range(0x60, 0x68)),
	'earth':      list(range(0x68, 0x70)),
	'terracotta': list(range(0x70, 0x7A)),
	'slate':      list(range(0x80, 0x88)),
	'purple':     list(range(0x88, 0x90)),
	'blue':       list(range(0x90, 0x9A)),
	'red':        list(range(0xB2, 0xB9)),
	'orange':     list(range(0xC0, 0xC6)),
	'cc1':        list(range(0xC6, 0xCE)),  # company colour: recoloured by the game
	'cc2':        list(range(0x50, 0x58)),  # second company colour (2CC)
}

# Indices a static (not recoloured) surface may use when it has no ramp: everything but the specials.
_EXCLUDED = {0} | set(range(0xC6, 0xCE)) | set(range(0x50, 0x58)) | set(range(0xD7, 0xFF))
FREE_INDICES = np.array([i for i in range(256) if i not in _EXCLUDED])


def srgb_to_linear(c):
	c = np.asarray(c, dtype=np.float64)
	return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def luminance(rgb):
	"""Relative luminance of sRGB values in 0..1 (last axis = channels)."""
	return srgb_to_linear(rgb) @ np.array([0.2126, 0.7152, 0.0722])


def _lab(rgb):
	lin = srgb_to_linear(rgb)
	m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
	xyz = lin @ m.T / np.array([0.9505, 1.0, 1.089])
	f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
	return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


PAL_LUM = luminance(PALETTE / 255.0)
_PAL_LAB = _lab(PALETTE / 255.0)


def ramp_index(ramp, lum, steps_darker=None):
	"""Palette indices for luminances (any shape), each the ramp entry closest in perceived lightness.

	steps_darker (same shape, ints) moves a pixel that many entries down the ramp, clamped: used to
	darken outlines the way drawn sprites do."""
	idx = np.array(RAMPS[ramp])
	# Compare in L* (cube root), so a ramp's dark end is not starved of pixels.
	rl = np.cbrt(PAL_LUM[idx])
	pos = np.abs(np.cbrt(np.asarray(lum))[..., None] - rl).argmin(-1)
	if steps_darker is not None:
		pos = np.clip(pos - steps_darker, 0, len(idx) - 1)
	return idx[pos]


def nearest_index(rgb):
	"""Palette indices for sRGB colours (0..1, shape ...x3), nearest in Lab among the free indices."""
	lab = _lab(np.asarray(rgb))
	d = ((lab[..., None, :] - _PAL_LAB[FREE_INDICES]) ** 2).sum(-1)
	return FREE_INDICES[d.argmin(-1)]
