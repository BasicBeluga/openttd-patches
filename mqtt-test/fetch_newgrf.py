#!/usr/bin/env python3
"""Download the NewGRFs a save needs from BaNaNaS, at the exact versions it was played with.

  mqtt-test/fetch_newgrf.py                              # all of newgrf/green_co_1969.tsv
  mqtt-test/fetch_newgrf.py --groups vehicles,industries,economy
  mqtt-test/fetch_newgrf.py --list                       # what the list holds and what is here already

A list (newgrf/*.tsv) names each NewGRF by GRF id and MD5, as the server log prints them when a save's
NewGRFs are missing. BaNaNaS's CDN serves every version it holds under that pair, over plain HTTPS
(https://bananas-cdn.openttd.org/newgrf/<grf id>/<md5>/<name>.tar.gz), so no BaNaNaS content id, and no
connection to the content server on TCP port 3978, is needed: the cloud environment cannot reach that port.

Each download is unpacked to a .tar in newgrf/bananas/ (as the game's own content download does: OpenTTD
reads NewGRFs straight from a .tar), after checking that it holds a .grf with the MD5 the list asks for,
computed the way OpenTTD does. Files already there are checked again, not downloaded again.

These files are not committed: they are 55 MB together, and several are under licences other than the GPL
(the list's licence column, as BaNaNaS gives it). newgrf/bananas/ is ignored by git.
"""

import argparse
import gzip
import hashlib
import io
import os
import sys
import tarfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CDN = "https://bananas-cdn.openttd.org/newgrf/{grfid}/{md5}/{grfid}.tar.gz"
USER_AGENT = "openttd-mqtt-test/1.0"  # the CDN refuses urllib's default
GRF_V2_SIG = b"\0\0GRF\x82\x0d\x0a\x1a\x0a"


def grf_md5(data):
	"""MD5 of a .grf as OpenTTD computes it (CalcGRFMD5Sum): container version 2 hashes only the data section."""
	size = len(data)
	if len(data) >= 14 and data[:10] == GRF_V2_SIG:
		size = min(size, 14 + int.from_bytes(data[10:14], "little"))
	return hashlib.md5(data[:size]).hexdigest().upper()


def tar_has_grf(tar_bytes, md5):
	"""Whether a .tar holds a .grf with this MD5."""
	with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
		for member in tar.getmembers():
			if member.isfile() and member.name.lower().endswith(".grf"):
				if grf_md5(tar.extractfile(member).read()) == md5:
					return True
	return False


def read_list(path):
	entries = []
	with open(path, encoding="utf-8") as f:
		for line in f:
			if not line.strip() or line.startswith("#"):
				continue
			grfid, md5, group, version, licence, name = line.rstrip("\n").split("\t")
			entries.append({"grfid": grfid.upper(), "md5": md5.upper(), "group": group, "version": version,
					"licence": licence, "name": name})
	return entries


def fetch(entry, dest):
	"""Make sure dest holds this NewGRF. Returns 'here', 'downloaded' or an error message."""
	path = os.path.join(dest, f"{entry['grfid']}-{entry['md5']}.tar")
	if os.path.exists(path):
		with open(path, "rb") as f:
			if tar_has_grf(f.read(), entry["md5"]):
				return "here"
	url = CDN.format(grfid=entry["grfid"].lower(), md5=entry["md5"].lower())
	request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
	try:
		with urllib.request.urlopen(request, timeout=120) as response:
			data = gzip.decompress(response.read())
	except (urllib.error.URLError, OSError, EOFError) as e:
		return f"download failed ({e})"
	if not tar_has_grf(data, entry["md5"]):
		return "downloaded, but no .grf in it has the expected MD5"
	tmp = path + ".part"
	with open(tmp, "wb") as f:
		f.write(data)
	os.replace(tmp, path)
	return "downloaded"


def main():
	parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	parser.add_argument("list_file", nargs="?", metavar="list", default=os.path.join(HERE, "newgrf", "green_co_1969.tsv"),
			help="NewGRF list (default newgrf/green_co_1969.tsv)")
	parser.add_argument("--groups", help="only these groups, comma-separated (e.g. vehicles,industries,economy)")
	parser.add_argument("--dest", default=os.path.join(HERE, "newgrf", "bananas"), help="where to put them")
	parser.add_argument("--list", action="store_true", help="show the list and which are here, download nothing")
	args = parser.parse_args()

	entries = read_list(args.list_file)
	if args.groups:
		groups = set(args.groups.split(","))
		unknown = groups - {e["group"] for e in entries}
		if unknown:
			sys.exit(f"no such group in {args.list_file}: {', '.join(sorted(unknown))}")
		entries = [e for e in entries if e["group"] in groups]

	if args.list:
		for e in entries:
			here = os.path.exists(os.path.join(args.dest, f"{e['grfid']}-{e['md5']}.tar"))
			print(f"{'here   ' if here else 'missing'} {e['grfid']} {e['group']:<14} {e['licence']:<17} {e['name']}")
		return

	os.makedirs(args.dest, exist_ok=True)
	failed = 0
	for i, e in enumerate(entries, 1):
		result = fetch(e, args.dest)
		print(f"[{i}/{len(entries)}] {e['grfid']} {e['name']}: {result}", flush=True)
		if result not in ("here", "downloaded"):
			failed += 1
	print(f"{len(entries) - failed} of {len(entries)} NewGRFs in {args.dest}")
	if failed:
		sys.exit(1)


if __name__ == "__main__":
	main()
