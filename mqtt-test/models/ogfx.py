#!/usr/bin/env python3
"""Read sprite definitions from an OpenGFX source checkout (https://github.com/OpenTTD/OpenGFX).

OpenGFX describes its sprites in .pnml files: NML run through the C preprocessor. This module
preprocesses one of its root files (ogfx1_base.pnml, ogfxc_arctic.pnml, ...) with cpp and
reads the parts that matter for picking sprites out of the PNG sheets:

    template NAME(params) { items }
    base_graphics NAME(first_id, "file.png") { items }
    replacenew [NAME](TYPE, "file.png"[, offset]) { items }    (the extra set; by Action 5 type)
    if (climate == CLIMATE_...) { ... } else { ... }           (other conditions count as true)

where an item is a real sprite [x, y, w, h, xoff, yoff, FLAGS..., "file"], a template call, or a
recolour_sprite { from: to; a..b: c..d; } table. Expressions are integer arithmetic only, evaluated
by a small parser here: nothing from the checkout is executed.
"""

import os
import re
import subprocess

TOKEN = re.compile(r'\s*(?:(0x[0-9A-Fa-f]+|\d+)|("(?:[^"\\]|\\.)*")|([A-Za-z_]\w*)|(\.\.|==|!=|<=|>=|&&|\|\||[-+*/%(){}\[\],;:<>=!&|?.]))')


def tokenize(text):
	out, pos = [], 0
	while True:
		m = TOKEN.match(text, pos)
		if not m:
			rest = text[pos:].strip()
			if rest:
				raise ValueError(f'cannot read {rest[:40]!r}')
			return out
		num, s, ident, punct = m.groups()
		if num is not None:
			out.append(('num', int(num, 16) if num[:2] in ('0x', '0X') else int(num)))
		elif s is not None:
			out.append(('str', s[1:-1]))
		elif ident is not None:
			out.append(('id', ident))
		else:
			out.append(('p', punct))
		pos = m.end()
		if pos >= len(text) or not text[pos:].strip():
			return out


class Sprite:
	__slots__ = ('file', 'x', 'y', 'w', 'h', 'xoff', 'yoff')

	def __init__(self, file, x, y, w, h, xoff, yoff):
		self.file, self.x, self.y, self.w, self.h, self.xoff, self.yoff = file, x, y, w, h, xoff, yoff

	def __repr__(self):
		return f'Sprite({self.file!r}, {self.x}, {self.y}, {self.w}, {self.h}, {self.xoff}, {self.yoff})'


class Recolour:
	__slots__ = ('map',)

	def __init__(self, m):
		self.map = m  # list of 256 palette indices


class Parser:
	def __init__(self, tokens):
		self.t, self.i = tokens, 0
		self.templates = {}
		self.sprites = {}  # id -> Sprite or Recolour
		self.replacements = {}  # replacenew blocks: Action 5 type name -> {offset: Sprite or Recolour}
		self.spritesets = {}  # NewGRF spriteset blocks: name -> [Sprite or Recolour]
		self.climate = 0  # for if (climate == CLIMATE_...) blocks
		self.taken = True  # whether the last if/else branch was entered

	def peek(self, k=0):
		return self.t[self.i + k] if self.i + k < len(self.t) else (None, None)

	def take(self, kind=None, val=None):
		tok = self.peek()
		if (kind and tok[0] != kind) or (val is not None and tok[1] != val):
			raise ValueError(f'expected {val or kind}, found {tok} at token {self.i}')
		self.i += 1
		return tok

	def skip_block(self):
		depth = 0
		while self.i < len(self.t):
			k, v = self.take()
			if (k, v) == ('p', '{'):
				depth += 1
			elif (k, v) == ('p', '}'):
				depth -= 1
				if depth == 0:
					return

	def raw_until(self, closers):
		"""Tokens of one argument, up to a top-level token in closers."""
		depth, out = 0, []
		while True:
			k, v = self.peek()
			if k == 'p' and v in closers and depth == 0:
				return out
			if k == 'p' and v in '([{':
				depth += 1
			if k == 'p' and v in ')]}':
				depth -= 1
			out.append(self.take())

	def parse(self):
		while self.i < len(self.t):
			k, v = self.peek()
			if (k, v) == ('id', 'template'):
				self.take()
				name = self.take('id')[1]
				self.take('p', '(')
				params = []
				while self.peek() != ('p', ')'):
					params.append(self.take('id')[1])
					if self.peek() == ('p', ','):
						self.take()
				self.take()
				start = self.i
				self.skip_block()
				self.templates[name] = (params, self.t[start + 1:self.i - 1])
			elif (k, v) == ('id', 'base_graphics'):
				self.take()
				if self.peek()[0] == 'id':
					self.take()
				self.take('p', '(')
				args = self.args()
				first = evaluate(args[0], {})
				file = args[1][0][1] if len(args) > 1 and args[1] and args[1][0][0] == 'str' else ''
				self.take('p', '{')
				body = self.raw_until('}')
				self.take('p', '}')
				for n, item in enumerate(self.items(body, {}, file)):
					self.sprites[first + n] = item
			elif (k, v) == ('id', 'if'):
				self.take()
				self.take('p', '(')
				cond = self.raw_until(')')
				self.take('p', ')')
				self.branch(self.condition(cond))
			elif (k, v) == ('id', 'else'):
				self.take()
				if self.taken:
					if self.peek() == ('id', 'if'):
						self.take()
						self.take('p', '(')
						self.raw_until(')')
						self.take('p', ')')
					self.skip_block()
				elif self.peek() == ('p', '{'):
					self.branch(True)
			elif (k, v) == ('p', '}'):
				self.take()  # end of an if block we entered
				self.taken = True
			elif (k, v) == ('id', 'replacenew'):
				self.take()
				if self.peek()[0] == 'id' and self.peek(1) == ('p', '('):
					self.take()  # block name
				self.take('p', '(')
				args = self.args()
				kind = args[0][0][1]
				file = args[1][0][1] if len(args) > 1 and args[1] and args[1][0][0] == 'str' else ''
				offset = evaluate(args[2], {}) if len(args) > 2 else 0
				self.take('p', '{')
				body = self.raw_until('}')
				self.take('p', '}')
				table = self.replacements.setdefault(kind, {})
				for n, item in enumerate(self.items(body, {}, file)):
					table[offset + n] = item
			elif (k, v) == ('id', 'spriteset'):
				self.take()
				self.take('p', '(')
				args = self.args()
				name = args[0][0][1]
				file = args[1][0][1] if len(args) > 1 and args[1] and args[1][0][0] == 'str' else ''
				self.take('p', '{')
				body = self.raw_until('}')
				self.take('p', '}')
				self.spritesets[name] = list(self.items(body, {}, file))
			elif k == 'id' and self.peek(1)[1] in ('{', '('):
				# grf {...}, replace (...) {...}, other blocks we do not need
				while self.peek() != ('p', '{'):
					self.take()
				self.skip_block()
			else:
				self.take()
		return self

	def branch(self, take):
		self.taken = take
		if take:
			self.take('p', '{')
		else:
			self.skip_block()

	CLIMATES = {'CLIMATE_TEMPERATE': 0, 'CLIMATE_ARCTIC': 1, 'CLIMATE_TROPICAL': 2, 'CLIMATE_TOYLAND': 3}

	def condition(self, cond):
		"""Only climate tests matter here; any other condition (platform, version) counts as true."""
		if len(cond) == 3 and cond[0] == ('id', 'climate') and cond[2][1] in self.CLIMATES:
			same = self.climate == self.CLIMATES[cond[2][1]]
			return same if cond[1][1] == '==' else (not same if cond[1][1] == '!=' else True)
		return True

	def args(self):
		out = []
		while self.peek() != ('p', ')'):
			out.append(self.raw_until(',)'))
			if self.peek() == ('p', ','):
				self.take()
		self.take()
		return out

	def items(self, tokens, env, file):
		sub = Parser(tokens)
		sub.templates = self.templates
		while sub.i < len(sub.t):
			k, v = sub.peek()
			if (k, v) == ('p', '['):
				sub.take()
				fields = []
				while sub.peek() != ('p', ']'):
					fields.append(sub.raw_until(',]'))
					if sub.peek() == ('p', ','):
						sub.take()
				sub.take()
				nums, f = [], file
				for fld in fields:
					if len(fld) == 1 and fld[0][0] == 'str':
						f = fld[0][1]
					elif len(fld) == 1 and fld[0][0] == 'id' and fld[0][1] not in env:
						pass  # flag: ANIM, NOCROP, ...
					elif len(fld) == 1 and fld[0][0] == 'id' and isinstance(env.get(fld[0][1]), str):
						f = env[fld[0][1]]
					else:
						val = evaluate(fld, env)
						if isinstance(val, int):
							nums.append(val)
				yield Sprite(f, *nums[:6]) if len(nums) >= 6 else None
			elif (k, v) == ('id', 'recolour_sprite'):
				sub.take()
				sub.take('p', '{')
				m = list(range(256))
				while sub.peek() != ('p', '}'):
					src = sub.raw_until(':')
					sub.take('p', ':')
					dst = sub.raw_until(';')
					sub.take('p', ';')
					a, b = span(src, env)
					c, d = span(dst, env)
					for n in range(b - a + 1):
						m[a + n] = c + (n if d != c else 0)
				sub.take()
				yield Recolour(m)
			elif k == 'id' and sub.peek(1) == ('p', '('):
				name = sub.take()[1]
				sub.take()
				args = sub.args()
				params, body = self.templates[name]
				inner = {}
				for p, a in zip(params, args):
					inner[p] = a[0][1] if len(a) == 1 and a[0][0] == 'str' else (
						env[a[0][1]] if len(a) == 1 and a[0][0] == 'id' and isinstance(env.get(a[0][1]), str) else
						(evaluate(a, env) if not (len(a) == 1 and a[0][0] == 'id' and a[0][1] not in env) else a[0][1]))
				yield from self.items(body, inner, file)
			else:
				sub.take()


def span(tokens, env):
	for n, tok in enumerate(tokens):
		if tok == ('p', '..'):
			return evaluate(tokens[:n], env), evaluate(tokens[n + 1:], env)
	v = evaluate(tokens, env)
	return v, v


def evaluate(tokens, env):
	"""Integer arithmetic: numbers, parameters, + - * / % and parentheses."""
	pos = 0

	def atom():
		nonlocal pos
		k, v = tokens[pos]
		pos += 1
		if k == 'num':
			return v
		if k == 'id':
			val = env.get(v, 0)
			return val if isinstance(val, int) else 0
		if (k, v) == ('p', '('):
			r = expr()
			pos += 1
			return r
		if (k, v) == ('p', '-'):
			return -atom()
		if (k, v) == ('p', '+'):
			return atom()
		raise ValueError(f'bad expression {tokens}')

	def term():
		nonlocal pos
		r = atom()
		while pos < len(tokens) and tokens[pos] in (('p', '*'), ('p', '/'), ('p', '%')):
			op = tokens[pos][1]
			pos += 1
			b = atom()
			r = r * b if op == '*' else (int(r / b) if op == '/' else r % b)
		return r

	def expr():
		nonlocal pos
		r = term()
		while pos < len(tokens) and tokens[pos] in (('p', '+'), ('p', '-')):
			op = tokens[pos][1]
			pos += 1
			b = term()
			r = r + b if op == '+' else r - b
		return r

	return expr()


def load(ogfx_dir, root):
	"""Sprites defined by one OpenGFX root .pnml file, as {sprite number: Sprite or Recolour}."""
	text = subprocess.run(['cpp', '-P', '-nostdinc', '-undef', '-w', '-I', ogfx_dir, os.path.join(ogfx_dir, root)],
		check=True, capture_output=True, text=True).stdout
	return Parser(tokenize(text)).parse().sprites


def load_extra(ogfx_dir, climate):
	"""replacenew blocks of the extra set (ogfxe_extra.pnml) for one climate: {Action 5 type: {offset: sprite}},
	and its NewGRF spritesets under the key 'SPRITESETS': {name: [sprite]}."""
	text = subprocess.run(['cpp', '-P', '-nostdinc', '-undef', '-w', '-I', ogfx_dir, os.path.join(ogfx_dir, 'ogfxe_extra.pnml')],
		check=True, capture_output=True, text=True).stdout
	p = Parser(tokenize(text))
	p.climate = climate
	p.parse()
	return {**p.replacements, 'SPRITESETS': p.spritesets}


def load_climates(ogfx_dir, landscape_sprite_h):
	"""{climate: {sprite id: sprite}} for 0 temperate .. 3 toyland, with each climate's replacements applied.

	A climate file numbers its sprites from 0; OpenTTD puts them at the sprite ids listed for it in
	src/table/landscape_sprite.h, in order.
	"""
	base = load(ogfx_dir, 'ogfx1_base.pnml')
	tables = re.findall(r'_landscape_spriteindexes_(\w+)\[\] = \{(.*?)\};', open(landscape_sprite_h).read(), re.S)
	ranges = {name: [(int(a, 0), int(b, 0)) for a, b in re.findall(r'\{\s*(0x[0-9A-Fa-f]+|\d+)\s*,\s*(0x[0-9A-Fa-f]+|\d+)\s*\}', body)] for name, body in tables}
	out = {0: base}
	for climate, name, root in ((1, 'arctic', 'ogfxc_arctic.pnml'), (2, 'tropic', 'ogfxh_tropical.pnml'), (3, 'toyland', 'ogfxt_toyland.pnml')):
		local = load(ogfx_dir, root)
		merged = dict(base)
		k = 0
		for a, b in ranges[name]:
			for sid in range(a, b + 1):
				if k in local:
					merged[sid] = local[k]
				k += 1
		out[climate] = merged
	return out
