# NewGRFs for the test harness

## firs.grf: FIRS Industry Replacement Set 5.2.0

Used by `steeltown.cfg` (FIRS's first parameter = 3, the Steeltown economy).

- Author: andythenorth and the FIRS contributors. Licence: GNU GPL v2 (as OpenTTD, see `COPYING.md`).
- Source: https://github.com/andythenorth/firs, tag `5.2.0` (commit `1287066e20c057a0ae303e0c62f890993cc151ce`).
  This file is that source, unmodified, built with `make grf` and nml 0.9.0.
- GRF id `F1250009`, the same as FIRS Industries 5 5.2.0 on BaNaNaS; OpenTTD reports it as
  "FIRS Industry Replacement Set 5.2.0". md5 of this build: `729d4c61581cbea48fc5151ce8d9a51f`
  (a build from source can differ in bytes from the BaNaNaS upload; games made with one load with the other
  only if the md5 matches, so use this file for saves made by the harness).

It is committed because the cloud environment could not download from BaNaNaS when it was added (the content
service needs raw TCP on port 3978; `fetch_newgrf.py` below now uses BaNaNaS's HTTPS CDN instead). To rebuild it:

```bash
git clone --depth 1 --branch 5.2.0 https://github.com/andythenorth/firs
python3 -m venv venv && venv/bin/pip install nml chameleon Pillow markdown
cd firs && PATH=../venv/bin:$PATH make grf    # writes generated/firs.grf
```

## green_co_1969.tsv: the 92 NewGRFs of the Green & Co. save

The NewGRFs of the player's save behind `../green_co_1969.json` (14 Aug 1969), by GRF id and MD5, with the
group each falls in (vehicles, industries and economy matter for the simulation; stations, infrastructure,
landscape, objects and the category separators are mostly cosmetic) and the licence BaNaNaS gives for that
version. Every one is on BaNaNaS at the exact MD5 the save asks for. Download them with

```bash
mqtt-test/fetch_newgrf.py                    # all 92 into newgrf/bananas/, 55 MB
mqtt-test/fetch_newgrf.py --groups vehicles,industries,economy
```

or let `run.sh` do it: `NEWGRFS=green_co_1969 LOAD=<the save> mqtt-test/run.sh`. They are not committed:
most are GPL, but xUSSR, VAST, VAST+ Fences, U&Bridges and SNO are CC-BY-NC-SA 3.0, Generic buffer-stops is
CC-BY-SA 3.0 and the STGFX Trolleybus Set has a custom licence. On a newly generated map (not the save,
which keeps its own NewGRF parameters), U&RaTT with its default parameters leaves towns no road type to build
and map generation fails, and V4 Trains with its defaults disables itself ("No regions enabled").

Other NewGRFs placed in this folder are ignored by git.
