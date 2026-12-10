# grf-pipeline: 3D models to NewGRF sprites

Renders 3D assets in Blender the way OpenTTD projects the world, turns the renders into game sprites
(8bpp in the TTD palette, and 32bpp with company-colour masks at 1x, 2x and 4x zoom), and compiles them
into a NewGRF with nml. It has two placeable objects so far (Landscaping > Place Object > "3D pipeline"):
- **Old Street Lantern**: a real glTF model (Khronos sample asset, CC0), image-textured, imported as it is.
- **Suzanne Monument**: Blender's Suzanne on a stone plinth, built by a script; the statue takes its owner's colour.

## Quick start

```bash
apt-get install -y blender python3-numpy xvfb xdotool imagemagick   # Blender 4.0 from Ubuntu is enough
pip install nml
grf-pipeline/build.py                                  # -> grf-pipeline/out/pipeline.grf
```

`python3-numpy` is for Blender's own Python, whose glTF importer needs it. Renders are cached:
`build.py` renders an asset again only when something it depends on changes (`--force` renders anyway).

Checks:

```bash
grf-pipeline/verify/alignment.py             # a rendered tile vs the game's ground tile: PASS/FAIL
```

```bash
grf-pipeline/verify/compare.py               # docs/reference_sheet.png: our sprites next to OpenGFX's
```

```bash
grf-pipeline/verify/run.sh 32bpp-anim        # in game; or 8bpp-optimized
```

The first two read OpenGFX's sources: set `OPENGFX` to a checkout, or they clone it into
`verify/opengfx`.

`run.sh` needs a graphical build, because the repo's `build/` is a dedicated server:

```bash
mkdir -p build-gfx && cd build-gfx && cmake .. -DCMAKE_BUILD_TYPE=Release -DOPTION_DEDICATED=OFF && make -j4 openttd
```

It starts a small flat map under Xvfb. The `PlaceObjects` game script builds every view of every pipeline
object beside the biggest town. Then the script opens the Place Object window and places one more by
clicking, as a player would. Screenshots go in `verify/out/<blitter>/`.

To use the GRF in a normal game, copy `out/pipeline.grf` into your OpenTTD `newgrf/` folder.

## Layout

| Path | What |
| --- | --- |
| `build.py` | Driver: merge defaults and presets into each asset's spec, render (cached), post-process, write NML, run nmlc. |
| `pipeline/defaults.json` | House style shared by all assets: lighting, shading, shadows, offset calibration, samples. |
| `pipeline/materials.json` | Material presets (stone, brick, wood, metal, glass, roof tiles, company paint, textured families). |
| `pipeline/render.py` | Blender stage: import and fit, camera, sun; per view: beauty, albedo, material-id and shadow renders at 4x. |
| `pipeline/post.py` | Downsampling, palette ramps, outline, alpha cut, company-colour masks, shadows, cropping, offsets, sheets. |
| `pipeline/ttdpal.py` | The TTD palette (nml's copy, so PNGs match it exactly), its shade ramps, and the 16 company colour ramps. |
| `assets/<id>/asset.json` | One asset: model source and fit, footprint, height, views, materials, feature properties. |
| `assets/lantern/` | `Lantern.glb` as downloaded (see `SOURCE.md` for origin and licence). |
| `assets/suzanne/scene.py` | Builds Suzanne and plinth in Blender (a model can be a script, `.glb`/`.gltf`, `.obj` or `.blend`). |
| `verify/alignment.py`, `verify/plate/` | Alignment test: a flat tile-sized plate through the pipeline vs OpenGFX's flat tile. |
| `verify/compare.py` | Reference sheet against OpenGFX sprites (`docs/reference_sheet.png`). |
| `verify/run.sh`, `verify.cfg`, `game/` | In-game check: config, `PlaceObjects` game script, screenshots. |

## Asset spec

```json
{
	"id": "lantern", "name": "Old Street Lantern", "feature": "object",
	"model": {"file": "Lantern.glb", "fit": {"rotate_z": 0, "height": 0.62}},
	"footprint": [1, 1], "max_height": 0.7, "views": 4, "ground_shadow": true,
	"materials": {"LanternPost_Mat": {"preset": "textured_wood_iron"}},
	"object": {"class": "3DPL", "class_name": "3D pipeline", "build_cost_multiplier": 2,
		"remove_cost_multiplier": 1, "height": 3, "introduction_year": 1850}
}
```

- `model.fit`: for imported models in their own units. Turns the model by `rotate_z` degrees, then scales it
  to `height` tiles (or by `scale`). Its bounding box is centred on the footprint and stood on the ground.
  The build prints the fitted size and warns if the model overhangs the footprint.
- `materials`: keyed by the model's material names. Each is a `preset` from `pipeline/materials.json`, with
  any keys overridden:
  - `colour`, `roughness` and `metallic` replace the model's own surface; without `colour`, its textures stay.
  - `ramps` lists the palette ramps 8bpp may use; `ramp` names one ramp; `cc1` or `cc2` makes it company colour.
  - `emission: false` turns off glow.
- `max_height` (tiles) sizes the canvas and the bounding box.
- Anything in `pipeline/defaults.json` can be overridden per asset.

## How it works

### Camera

One Blender unit is one tile, with the game's axes: +x is screen bottom-left (south-west), +y is screen
bottom-right (south-east), and +z is up. The tile's north corner is the origin. The game draws a world point at

```
screen x = 32 (y - x)          pixels at normal zoom
screen y = 16 (x + y) - 39.19 z
```

That is an orthographic camera at 30 degrees elevation, rotated 45 degrees, with one tile of height at
32·sqrt(1.5) = 39.19 px. `render.py` builds that camera for an image whose tile north corner lands on a known
pixel. It then checks Blender's projection of several points against the formula and stops if they differ by
more than 0.01 px. Sprite offsets come straight from the crop.

**Calibration.** The game's pixel grid is not an exact projection. Its flat tile is 64x31 pixels, where the
projection gives 62x32, so the tile's corner sits at (+1, −0.5) px from where the formula puts it. The camera
is shifted by that `offset_calibration`. Renders are 4x, so half a pixel is exact. `verify/alignment.py`
measured it, and checks it: the plate covers the game's tile with 0.999 overlap and centres within 0.03 px.
The 2x and 4x sprites match the 1x one.

Views are made by turning the model 90 degrees about its footprint centre. The camera and sun stay fixed, as
in game, so the light always comes from the same side of the screen.

### Lighting (measured from OpenGFX)

The OpenGFX lighthouse shows the convention. Its south-east (screen right) side is lit and its brightest
strip is at the right edge. Its south-west (screen left) side is in shade, about half as bright. So:
- **Sun**: comes from the screen's right (the east corner), swung 25 degrees towards the viewer, 40 degrees up.
- **Sky fill**: an even, slightly blue fill, so shaded faces stay readable rather than going black.
- **Self-shadowing**: yes, e.g. the head's shadow on the plinth top.

All of this lives in `pipeline/defaults.json` and is shared, so every asset is lit alike.

### Render passes

For each view, at 4x:
- **beauty**: the shaded image, RGBA.
- **albedo**: every surface's own colour, unlit, with textures. Every material is swapped for an emission of
  whatever fed its base colour.
- **id**: each material as a flat colour, one sample per pixel.
- **shadow** (with `ground_shadow`): a shadow-catcher plane, the model hidden from the camera but still casting.
  Drawn sprites keep shadows short, so this pass uses a steeper sun (`shadow.sun_elevation`, 62 degrees); a
  thin pole at the shading sun's 40 degrees threw a shadow longer than the tile.

### Colour: 8bpp

The renders are box-filtered down to 1x. The alpha channel is cut at 50%, because 8bpp has no partial
transparency. Each pixel's material is a majority vote of the id pass. Then each pixel is drawn from a
**palette ramp**, the run of indices one hue goes through from dark to light, which is how drawn TTD sprites
are shaded:
- **Fixed colours**: the material lists ramps. Each pixel takes the ramp nearest its *albedo* (in Lab, hue
  weighted over lightness), then the entry in it nearest its rendered lightness. So on the lantern, wood goes
  to the browns and iron to the greys, from one texture, and 8bpp matches 32bpp in lightness.
- **Company colour** (`cc1`, C6–CD; `cc2`, 50–57): the game recolours these, so light levels (rendered over
  unlit luminance) are spread over the whole ramp.
- **No ramps**: nearest colour (Lab) among indices that neither animate nor recolour.
- **Outline**: silhouette pixels go one ramp step darker, as in drawn sprites.

Indices kept out of static sprites: 00 (transparent), C6–CD and 50–57 (recolour), D7–E2 (unused) and
E3–FE (animated).

### Colour: 32bpp

The RGBA render is used as it is at 4x, 2x and 1x, with soft edges. Company-coloured pixels also get an 8bpp
**mask**. The game draws a masked pixel as the owner's colour for that mask entry, scaled by brightness
`max(r,g,b)/128`, and spreads any overflow towards white (`ReallyAdjustBrightness`, `src/palette.cpp`). Two
problems turned up in game, and both are fixed:
- Rounding each pixel to its own ramp entry made contour rings, because a brightness cannot undo a *hue* step.
  The orange ramp runs from orange into yellow and cream. So every company-coloured pixel uses one entry
  (`cc_32bpp_entry`), and the brightness does all the shading.
- The owner could have any of 16 company colours (`ttdpal.COMPANY_COLOUR_RAMPS`, OpenGFX's recolour tables),
  whose ramps step differently. So the brightness is the one that is off by least across all 16
  (geometric mean).

### Ground shadows

OpenTTD draws shadows with the *transparent* recolour, which darkens whatever is underneath wherever the
sprite has a pixel: by a quarter in 8bpp, and by alpha/1024 in 32bpp (`src/blitter/32bpp_optimized.cpp`). So
the shadow sprite is just coverage. In 8bpp it is cut at `cutoff_8bpp`; in 32bpp the alpha is the shadow. It
goes in the spritelayout as a ground child sprite (before the building sprite), with `RECOLOUR_TRANSPARENT`.
That draws it on the ground at the tile's north corner, with the same offsets as the object. In game the
shadows are as subtle as the game's own.

### NewGRF

`build.py` writes, per asset:
- a `spriteset`: 8bpp at normal zoom, plus `alternative_sprites` for 32bpp at each zoom with masks;
- a shadow spriteset;
- a spritelayout: normal ground, shadow child sprite, and building sprite chosen by `view`;
- an `FEAT_OBJECTS` item (class, name, size, costs, `num_views`) and language strings.

### Caching

`out/renders/<id>/render_key` holds a hash of everything the renders depend on: the merged spec (less the
parts later stages read), the model and scene-script files, `render.py` and Blender's version. A rebuild with
nothing changed takes about 4 s instead of 60.

## Results

- Both objects render, compile (nmlc 0.9.0) and load.
- The game script builds all four views of each object.
- The Place Object window lists them with orientation previews, and clicking a tile places one owned by the
  company.
- With the 8bpp blitter the game uses the palette sprites; with 32bpp it uses the RGBA ones at every zoom.
- The lantern's wood and iron come out on separate ramps from one texture, and its lamp glows in 32bpp.
- Alignment test: PASS. Reference sheet: below.
- A clean build of both assets takes about 60 s (Cycles CPU, 64 samples, 4 views, 4 passes, at 4x).

Things the real model turned up:
- Blender's glTF importer needs numpy in Blender's own Python. Ubuntu's Blender is the system Python 3.12,
  hence `python3-numpy`.
- glTF models come in arbitrary units and positions, hence `fit`. The importer also brings lights and
  cameras, which `render.py` removes.
- Thin tall models throw long shadows, hence the shadow sun.

Known gaps:
- The lamp glass glows yellow in 32bpp but is pale grey in 8bpp: the ramp is picked from its unlit colour.
  Glows in TTD are done with the animated palette colours (E3–FE), which comes with animation (step 2).
- Thin parts mush at 1x (the lantern bracket, Suzanne's eyes). Drawn sprites exaggerate features. Later
  options are per-asset "pixel-art" passes, such as sharpening before quantising or a minimum line width.
- The style was compared with OpenGFX by eye on the reference sheet. OpenGFX has crisper, higher-contrast
  texture than smooth renders; a measurable target (e.g. luminance histograms of matching materials) would
  make tuning objective.
- The alignment test covers flat ground. Slopes and foundations come with step 2.

## Plan: from here to the whole gamut

The render and post stages are shared. Each feature adds a camera/view set, an asset spec section and an
NML template:

1. **Harden the core**: done. That covered:
   - an alignment test;
   - ground shadows;
   - a reference sheet;
   - `.glb` import on a real model;
   - a material library with ramp families for textures;
   - render caching;
   - 32bpp company colour that works for all 16 colours.
2. **Objects, larger**: multi-tile footprints (render once, then slice into per-tile sprites with each
   tile's bounding box so the game sorts them correctly), slopes/foundations, animation frames (the
   renderer just renders N frames per view), and lit windows and lamps on the animated palette.
3. **Town houses**: the same as objects, plus the house properties (population, acceptance, years,
   climates, town zones) and construction stages (render the model cut at heights, or with scaffolding).
4. **Trees**: growth stages (scaled models), climate variants, and ground shadows mattering more.
5. **Road vehicles and trains**: 8 directions (45 degree steps), not 4. Vehicle sprite offsets are
   relative to the vehicle's position, not a tile corner, so a second camera anchor is needed. Lengths in
   1/8 tile and articulated parts need cutting the model along its length. 2CC needs two masked ramps.
   Wagons with cargo need loaded and empty variants (render with cargo meshes on and off). The Khronos
   CesiumMilkTruck sample (CC-BY 4.0) would make a first test model.
6. **Stations and stops**: rail/road stop spritelayouts with separate ground, back, front and platform
   parts, rendered as separate passes so the game can sort trains between them.
7. **Aircraft and ships**: 8 directions, plus the aircraft's shadow sprite.

Throughout, the verify harness grows with each feature: the game script places or builds each new kind
and screenshots it, so every asset change is checked in the real game, in both blitters.

## Screenshots

Reference sheet: OpenGFX's sprites (top row) and ours, 8bpp and 32bpp, each view, on OpenGFX grass, with
company colour shown as red:

![reference sheet](docs/reference_sheet.png)

Normal zoom in game, 8bpp blitter (left) and 32bpp blitter (right), next to OpenGFX houses. Unowned objects
take a random company colour:

![normal zoom](docs/ingame_1x_8bpp_vs_32bpp.png)

4x zoom, 32bpp:

![4x zoom](docs/ingame_4x_32bpp.png)

The Place Object window, and one placed by clicking (company-owned, in the company's colour):

![picker](docs/ingame_picker_and_placed.png)
