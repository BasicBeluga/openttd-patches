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

It is committed because the cloud environment cannot download from BaNaNaS (the content service needs raw TCP
on port 3978). To rebuild it:

```bash
git clone --depth 1 --branch 5.2.0 https://github.com/andythenorth/firs
python3 -m venv venv && venv/bin/pip install nml chameleon Pillow markdown
cd firs && PATH=../venv/bin:$PATH make grf    # writes generated/firs.grf
```

Other NewGRFs placed in this folder are ignored by git.
