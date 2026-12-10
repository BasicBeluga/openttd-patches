# grf-pipeline: 3D models to NewGRF sprites (spike)

Renders 3D assets in Blender the way OpenTTD projects the world, turns the renders into game sprites
(8bpp in the TTD palette, and 32bpp with company-colour masks at 1x, 2x and 4x zoom), and compiles them
into a NewGRF with nml. The spike asset is Blender's Suzanne on a stone plinth, a placeable object
(Landscaping > Place Object > "3D pipeline" > "Suzanne Monument") whose statue takes its owner's colour.

## Quick start

```bash
apt-get install -y blender xvfb xdotool imagemagick   # Blender 4.0 from Ubuntu is enough
pip install nml
grf-pipeline/build.py                                  # -> grf-pipeline/out/pipeline.grf
```

To see it in game (needs a graphical build; the repo's `build/` is a dedicated server):

```bash
mkdir -p build-gfx && cd build-gfx && cmake .. -DCMAKE_BUILD_TYPE=Release -DOPTION_DEDICATED=OFF && make -j4 openttd
```

```bash
grf-pipeline/verify/run.sh 32bpp-anim        # or 8bpp-optimized
```

That starts a small flat map under Xvfb. The `PlaceObjects` game script builds every view of every
pipeline object beside the biggest town. Then the script opens the Place Object window and places one more
by clicking, as a player would. Screenshots go in `grf-pipeline/verify/out/<blitter>/`.

To use the GRF in a normal game, copy `out/pipeline.grf` into your OpenTTD `newgrf/` folder.

## Layout

| Path | What |
| --- | --- |
| `build.py` | Driver: for each asset, render, then post-process; then write NML and run nmlc. `--skip-render` reuses the renders when tuning the post stage. |
| `pipeline/defaults.json` | House style shared by all assets: lighting, shading-to-palette settings, samples. |
| `pipeline/render.py` | Blender stage (run by `blender -b --python`): camera, sun, per-view beauty and material-id renders at 4x. |
| `pipeline/post.py` | Downsampling, palette ramps, outline, alpha cut, company-colour masks, cropping, offsets, sprite sheets. |
| `pipeline/ttdpal.py` | The TTD palette (nml's copy, so PNGs match it exactly) and its shade ramps. |
| `assets/<id>/asset.json` | One asset: model source, footprint, height, views, material to ramp, feature-specific properties. |
| `assets/suzanne/scene.py` | Builds the spike's model in Blender (an asset can instead name a `.glb`, `.obj` or `.blend`). |
| `verify/` | Game config, `PlaceObjects` game script and `run.sh` for in-game screenshots. |

## How it works

### Camera

One Blender unit is one tile, with the game's axes: +x is screen bottom-left (south-west), +y is screen
bottom-right (south-east), and +z is up. The tile's north corner is the origin. The game draws a world point at

```
screen x = 32 (y - x)          pixels at normal zoom
screen y = 16 (x + y) - 39.19 z
```

That is an orthographic camera at 30 degrees elevation, rotated 45 degrees, with one tile of height at
32·sqrt(1.5) = 39.19 px. `render.py` builds that camera for an image whose tile north corner lands on a
known pixel. It then checks Blender's projection of several points against the formula and stops if they
differ by more than 0.01 px. The north corner's pixel is the sprite's origin, so sprite offsets come
straight from the crop. In game the objects sit centred on their tiles in both blitters.

Views are made by turning the model 90 degrees about its footprint centre. The camera and sun stay fixed, as
in game, so the light always comes from the same side of the screen.

### Lighting (measured from OpenGFX)

The OpenGFX lighthouse shows the convention. Its south-east (screen right) side is lit and its brightest
strip is at the right edge. Its south-west (screen left) side is in shade, about half as bright. So:
- **Sun**: comes from the screen's right (the east corner), swung 25 degrees towards the viewer, 40 degrees up.
- **Sky fill**: an even, slightly blue fill, so shaded faces stay readable rather than going black.
- **Cast shadows**: yes, on the object itself (e.g. the head on the plinth top). None on the ground yet (see below).

All of this lives in `pipeline/defaults.json` and is shared, so every asset is lit alike.

### Colour: 8bpp

The model is rendered at 4x and box-filtered down. The alpha channel is cut at 50%, because 8bpp has no
partial transparency. Each pixel's material comes from a separate flat-colour id render (majority vote
per block). It is then drawn with its material's **palette ramp**, the run of indices one hue goes through
from dark to light, which is how hand-drawn TTD sprites are shaded:
- **Fixed colours** (stone, brick, ...): the ramp entry nearest the render's lightness, so 8bpp and 32bpp match.
- **Company colour** (`cc1`, indices C6–CD, and `cc2` for 2CC): the game recolours these to the owner's
  colour, so light levels are spread over the whole ramp instead.
- **No ramp given**: nearest colour (Lab) among the indices that neither animate nor recolour.
- **Outline**: silhouette pixels go one ramp step darker, as in drawn sprites.

Indices kept out of static sprites: 00 (transparent), C6–CD and 50–57 (recolour), D7–E2 (unused) and
E3–FE (animated).

### Colour: 32bpp

The RGBA render is used as it is at 4x, 2x and 1x, with soft edges. Company-coloured pixels also get an 8bpp
**mask** holding their ramp entry. In those pixels the RGB is a grey *brightness*, with 128 meaning "the
palette colour as is". This matches what OpenTTD's 32bpp blitters do with a masked pixel
(`src/blitter/32bpp_optimized.cpp`: brightness = max(r,g,b)). The brightness aims at the ramp colours
interpolated at the pixel's exact shade, so neighbouring pixels that round to different entries meet
without a step. Without this, a white company colour showed contour rings.

### NewGRF

`build.py` writes one `spriteset` per asset: 8bpp at normal zoom, plus `alternative_sprites` for 32bpp
at each zoom with their masks. It also writes a spritelayout with the normal ground under a building sprite
chosen by `view`, an `FEAT_OBJECTS` item (class, name, size, costs, `num_views`) and the language file.

## Spike results

- Suzanne renders, compiles (nmlc 0.9.0) and loads. The game script builds all four views, the Place
  Object window lists the class, the object and four orientation previews, and clicking a tile places one
  owned by the company in its colour.
- With the 8bpp blitter the game uses the palette sprites; with 32bpp it uses the RGBA ones at every zoom.
  Unowned objects take a random company colour, so one row shows the recolouring working.
- The whole build takes about 10 s for one asset (Cycles CPU, 64 samples, 4 views at 4x).

Known gaps:
- No ground shadow. In 8bpp this should be a separate sprite drawn with the game's transparent recolour
  (as tree and house shadows are); in 32bpp, a translucent sprite. Needs a shadow-catcher pass.
- The sun and shading settings were tuned by eye against OpenGFX houses and a lighthouse. A side-by-side test
  sheet with more reference sprites would make that tuning repeatable.
- Offsets were checked by eye only. A flat 1x1 plate rendered through the pipeline, diffed against
  OpenGFX's flat ground sprite, would turn alignment into a test (`offset_calibration` in the spec is the hook).
- Textured materials (image textures, not flat colours) fall back to the nearest colour. They will need
  per-material ramp *families* (e.g. brick: red ramp with a brown ramp for mortar), or a palette-aware
  dither.
- Very small detail (Suzanne's eyes at 1x) mushes. Drawn sprites exaggerate features. Later options are
  per-asset "pixel-art" passes, such as hand-picked highlight pixels or sharpening before quantising.

## Plan: from here to the whole gamut

The render and post stages are shared. Each feature adds a camera/view set, an asset spec section and an
NML template:

1. **Harden the core** (next):
   - an alignment test (plate vs ground sprite)
   - ground shadows
   - a reference-comparison sheet
   - `.glb` import tested on a real model
   - a material library (stone, brick, glass, metal, roof tiles) mapped to ramps
   - caching of renders by spec hash
2. **Objects, larger**: multi-tile footprints (render once, then slice into per-tile sprites with each
   tile's bounding box so the game sorts them correctly), slopes/foundations, animation frames (the
   renderer just renders N frames per view).
3. **Town houses**: the same as objects, plus the house properties (population, acceptance, years,
   climates, town zones) and construction stages (render the model cut at heights, or with scaffolding).
4. **Trees**: growth stages (scaled models), climate variants, and ground shadows mattering more.
5. **Road vehicles and trains**: 8 directions (45 degree steps), not 4. Vehicle sprite offsets are
   relative to the vehicle's position, not a tile corner, so a second camera anchor is needed. Lengths in
   1/8 tile and articulated parts need cutting the model along its length. 2CC needs two masked ramps.
   Wagons with cargo need loaded and empty variants (render with cargo meshes on and off).
6. **Stations and stops**: rail/road stop spritelayouts with separate ground, back, front and platform
   parts, rendered as separate passes so the game can sort trains between them.
7. **Aircraft and ships**: 8 directions, plus the aircraft's shadow sprite.

Throughout, the verify harness grows with each feature: the game script places or builds each new kind
and screenshots it, so every asset change is checked in the real game, in both blitters.

## Screenshots

Normal zoom, 8bpp blitter (left) and 32bpp blitter (right), next to OpenGFX houses. Unowned objects take a
random company colour:

![normal zoom](docs/ingame_1x_8bpp_vs_32bpp.png)

4x zoom, 32bpp:

![4x zoom](docs/ingame_4x_32bpp.png)

The Place Object window, and one placed by clicking (company-owned, in the company's colour):

![picker](docs/ingame_picker_and_placed.png)
