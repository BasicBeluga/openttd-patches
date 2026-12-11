"""Read the 8-bit real sprites of a GRF file (container version 1), as src/spriteloader/grf.cpp does."""

import numpy as np


def read_v1(path):
	"""[(pixels HxW uint8 or None for a pseudo sprite, x_offs, y_offs)] in file order; index 0 is transparent."""
	d = open(path, 'rb').read()
	out, p = [], 0
	while p + 3 <= len(d):
		size, kind = int.from_bytes(d[p:p + 2], 'little'), d[p + 2]
		p += 3
		if size == 0:
			break  # end of the sprite section
		if kind == 0xFF:
			out.append((None, 0, 0))
			p += size
			continue
		h, w = d[p], int.from_bytes(d[p + 1:p + 3], 'little')
		xo, yo = (int.from_bytes(d[p + k:p + k + 2], 'little', signed=True) for k in (3, 5))
		p += 7
		num = w * h if kind & 0x02 else size - 8
		buf = bytearray()
		while len(buf) < num:  # the LZ-style compression every sprite has
			code = d[p] - 256 if d[p] >= 128 else d[p]
			p += 1
			if code >= 0:
				n = code or 0x80
				buf += d[p:p + n]
				p += n
			else:
				off = ((code & 7) << 8) | d[p]
				p += 1
				for _ in range(-(code >> 3)):
					buf.append(buf[-off])
		img = np.zeros((h, w), np.uint8)
		if kind & 0x08:  # rows of runs, with transparent gaps
			for y in range(h):
				q = buf[y * 2] | buf[y * 2 + 1] << 8
				while True:
					length, skip = buf[q] & 0x7F, buf[q + 1]
					last = buf[q] & 0x80
					img[y, skip:skip + length] = np.frombuffer(bytes(buf[q + 2:q + 2 + length]), np.uint8)
					q += 2 + length
					if last:
						break
		else:
			img[:] = np.frombuffer(bytes(buf[:w * h]), np.uint8).reshape(h, w)
		out.append((img, xo, yo))
	return out
