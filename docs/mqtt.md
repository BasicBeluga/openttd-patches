# Experimental MQTT bridge

Status: feasibility spike. Server-side only.

The server can push events to an MQTT broker and accept inbound messages,
instead of an external tool polling a GameScript. It uses
[libmosquitto](https://mosquitto.org/), which is dual licensed EPL-2.0 / EDL-1.0.
OpenTTD uses it under EDL-1.0 (BSD-3-Clause), which is GPLv2 compatible.
The bridge is optional: CMake enables it (`WITH_MOSQUITTO`) when it finds `libmosquitto-dev`.

## Usage (server console)

    mqtt connect <host> [<port>] [<topic prefix>]   # default port 1883, prefix "openttd"
    mqtt status
    mqtt allow_console on|off                         # off by default
    mqtt vehicle_events on|off                        # off by default; high volume
    mqtt map                                          # publish the whole map (also on connect and yearly)
    mqtt heatmap [off|daily|<ticks>]                  # how often vehicles are counted for vehicles/heatmap (default daily)
    mqtt publish <subtopic> <payload>
    mqtt disconnect

## Topics

| Topic | Direction | Content |
|---|---|---|
| `<prefix>/out/status` | out | `online` / `offline` (retained; `offline` is the last will) |
| `<prefix>/out/gamescript` | out | JSON sent by the GameScript with `GSAdmin.Send()` |
| `<prefix>/out/cmd` | out | every command sent for execution: `client_id`, `company`, `cmd`, `tile`, `x`, `y`, `frame`. Logged when queued, so commands that later fail during execution still appear |
| `<prefix>/out/economy/monthly` | out | at each month start: per company money, loan, profit this year, current-quarter income/expenses/cargo (reset at each quarter start, so read `last_quarter` in Jan/Apr/Jul/Oct), last completed quarter, company value, vehicle and station counts; which infrastructure sharing types are on, and per company the sharing fees paid and received this year (see Infrastructure sharing) |
| `<prefix>/out/fleet/monthly` | out | at each month start: every vehicle's profit this year, last year and lifetime (JGRPP), value, age, reliability and route; every route (shared order list) with its stops, their map position and JGRPP order occupancy (average load on departure); per vehicle its JGRPP timetable state (`timetable`: started, start tick, autofill, automate, auto-separation, scheduled dispatch); per stop the timetabled travel and wait times in ticks (`-1` when not timetabled) and the dispatch schedule it uses (`-1` for none); per route whether the timetable is complete, its total duration, and its scheduled dispatch schedules (start tick, period, max delay, name and slot offsets, all in ticks); the JGRPP tick clock and ticks per day (day length factor); the infrastructure sharing fees each route paid since the previous fleet snapshot (see Infrastructure sharing) |
| `<prefix>/out/cargo/monthly` | out | at each month start: the cargodist link graph of every cargo that has one (see below) |
| `<prefix>/out/map/tiles` | out | retained; when the bridge connects, on `mqtt map` and at each year start: every tile's height and type, with towns, industries, companies and bridges (see below) |

| `<prefix>/out/vehicles/heatmap` | out | at each month start: how often each tile had a vehicle on it since the last one, per company, vehicle type and moving, waiting or loading (see below). Off with `mqtt heatmap off` |
| `<prefix>/out/industry/monthly` | out | at each month start: every industry with its production, transported share and deliveries in the last complete month, the stations serving it, per cargo the map totals, and per industry type the cargos it produces and accepts (see below) |
| `<prefix>/out/vehicle/arrive` | out | a vehicle starts loading at a station: vehicle, unit, company, route, order index, station, JGRPP state tick, date, timetable lateness in ticks (`late`, negative when early, after the timetable update at that stop) and whether the vehicle's timetable has started (`tt`). Only with `vehicle_events on` |
| `<prefix>/out/vehicle/depart` | out | as `arrive`, plus `load` (percent of capacity on departure) and `income` (revenue settled during this stop, including transfer credits). Only with `vehicle_events on` |
| `<prefix>/out/chat` | out | chat messages |
| `<prefix>/out/client/join`, `client/quit` | out | client connects and disconnects |
| `<prefix>/out/company/new`, `company/remove` | out | company lifecycle |
| `<prefix>/out/console` | out | server console output (dedicated servers) |
| `<prefix>/out/error` | out | bridge errors |
| `<prefix>/in/gamescript` | in | JSON delivered to the GameScript as `GSEventAdminPort` |
| `<prefix>/in/console` | in | console command run on the server; only when `allow_console` is on |

`in/console` gives anyone who can publish to the broker full control of the server.
Only enable it with an authenticated, access-controlled broker.

## Vehicle events and routes

A route is a shared order list: vehicles sharing orders share a route id. Vehicle events let a
client draw string diagrams (time against position along the route) and attribute revenue to
stops. Revenue is settled while a vehicle unloads, before it departs, so the bridge adds up the
settled amounts per vehicle and reports them with the departure; this bookkeeping lives in the
bridge and never touches game state.

Volume: the test AIs' town buses produce about 5,800 events per game year per 75 buses.
At unlimited `game_speed` that is thousands of messages per second; leave vehicle events off
unless something consumes them.

JGRPP-specific data used: lifetime profit per vehicle, order occupancy per stop, the
`StateTicks` clock (monotonic across the whole game) and the day length factor.

## Cargodist: `cargo/monthly`

For each cargo with a link graph: its `cargo` id, `label`, `name` and distribution type
(`manual`, `asymmetric`, `symmetric`, or JGRPP's `asymmetric_equal` and `asymmetric_nearest`), then:

- `stations`: per station in the link graph its name, owner, map position, `link_graph`
  (the connected network it belongs to), `supply` per month and `acceptance` from the link
  graph, cargo `waiting` and `reserved` (being loaded), `rating` in percent (`-1` before
  any), `planned`: the monthly flow cargodist plans through the station, and `flows`:
  per origin station, how the flow from that origin splits over next hops
  (`{"origin": id, "via": [[next hop, flow], ...]}`; a next hop equal to the station itself
  means the cargo is delivered there).
- `links`: per link (one per direction) `from` and `to` station, monthly `capacity` and
  `usage`, `planned` monthly flow over it, cargo `waiting` at the origin to travel over it,
  and the average `travel_time` in ticks.

Capacity, usage, supply and planned flows are scaled to a month exactly as in the game's
link graph overlay. Cargo does not record its final destination, but following the per-origin
splits from station to station until the next hop is the station itself gives the planned
flow from each origin to each destination; the dashboard's flow matrix does this. With manual distribution there are no planned flows, and `waiting`
per link is 0 because cargo is not assigned to a next hop.

## World map: `map/tiles` and the 3D world view

A snapshot of the whole map, retained so a viewer that connects later gets it. JSON with:

- `size_x`, `size_y`, `date`, `year`, `tick`, `landscape` (0 temperate, 1 arctic, 2 tropic, 3 toyland), `snow_line` (arctic only, else `-1`).
- `data`: four planes of `size_x × size_y` bytes each, in tile index order (x fastest): `height` (tile corner height level, capped at 255), `class`, `detail` and `extra`. Deflated with zlib (`encoding` `deflate+base64`; browsers inflate it with `DecompressionStream('deflate')`), or plain `base64` in a build without zlib. A 256×256 map is about 70 kB, a 4096×4096 one about 18 MB.
- `towns` (name, position, population), `industries` (name, type, position, size), `industry_types` (type id → name), `companies` (name, colour index) and `bridges` (both ends, deck height level, transport type 0 rail / 1 road / 2 water, bridge type (0 for aqueducts), owner).
- `industry_gfx` and `station_gfx`, both `true`: industry tiles carry their tile graphics in `extra`, and station tiles theirs in the high nibble of `detail`.
- `airport_gfx`, `water_gfx` and `rail_signals`, all `true`: airport tiles carry the high four bits of their tile graphics in the high nibble of `extra`; ship depots and locks carry their part and direction in `detail`; rail tiles with signals carry which signals are present in the high nibble of `extra`. On those tiles the owner is a company, so it fits in the low nibble (an airport left without one has 15).
- `signal_side_right`: whether signals stand on the right of the track (the game setting).
- `signal_data`: per rail tile with signals, two numbers: the tile's index, then its signals. Bits 0–3 say
  which are green (as the present bits in `extra`); bits 4–7 give the type (bits 0–2: block, entry, exit,
  combo, path, one-way path, programmable, no-entry) and variant (bit 3, semaphore) of the signals on the
  track that uses present bits 2–3 (X, Y, upper or left), bits 8–11 those on the track that uses bits 0–1
  (lower or right). Light changes as trains pass, so it is as of the snapshot.
- `hq_size`, `true`: company headquarters tiles carry the headquarters' size (0–4) in the high bits of `extra`.

Snapshots from before these fields were added lack them; there, those bits are 0.

| `class` | Tile | `detail` | `extra` |
|---|---|---|---|
| 0 | void (map border) | | |
| 1–6 | grass, rough land, rocks, farm fields, snow, desert | density 0–3 | field type (fields) |
| 7 | trees | count (bits 0–2), ground (bits 4–6) | tree type |
| 8–11 | sea, coast, river, canal | | owner |
| 12 | lock | part (bits 0–1: middle, lower, upper), direction uphill (bits 2–3) | owner |
| 13 | ship depot | axis (bit 0), part (bit 1: north, south) | owner |
| 14 | house | residents per tile | house type; a NewGRF house as the original house it substitutes |
| 15 | industry | industry type | tile graphics: the original industry tile drawn (for a NewGRF tile, the original tile it substitutes), 255 for none |
| 16 | rail | track bits (X, Y, upper, lower, left, right), bit 6 signals | owner; with signals, which of the tile's four are present in the high nibble |
| 17 | rail depot | entrance direction | owner |
| 18 | road | road bits (NW, SW, SE, NE), tram bits in the high nibble | owner |
| 19 | level crossing | road axis (0 along x) | owner |
| 20 | road depot | entrance direction | owner |
| 21 | station | type (bits 0–3): rail, airport, truck, bus, oil rig, dock, buoy, rail waypoint, road waypoint; tile graphics (bits 4–7; a NewGRF rail station or waypoint layout as the plain platform of its axis; for airports the low four bits, a NewGRF airport tile as the tile it substitutes) | owner; for airports, the high four bits of the tile graphics in the high nibble |
| 22, 23 | tunnel entrance, bridge head | transport type (bits 0–1), direction (bits 2–3) | owner |
| 24 | object | object type (transmitter, lighthouse, statue, owned land, HQ, then NewGRF objects) | owner; for HQ, its size (0–4) in the high nibble |

Owners are company ids, 15 for a town and 16 for none.

Only reading the tiles runs on the game thread (about 0.3 s for 4096×4096); compressing and
sending run on a background thread (about 3.5 s more at that size), and `mqtt disconnect` waits
for it. The server console reports both times and the size.

The dashboard's 3D world view (`dashboard.html#world`; `mqtt-test/world.html` redirects there) draws it in 3D in the browser (WebGL2, no libraries): terrain with sea,
rivers and canals, trees, houses (height from residents), industries, stations, depots, bridges,
rail and road, with town and industry names. Drag to pan, right-drag or Shift-drag to rotate,
scroll to zoom; on touch, one finger pans and two fingers pinch and rotate; WASD or arrows move,
Q/E turn, R resets. A slider exaggerates height, and "Colour by owner" tints rail and stations by
company. Hovering shows what a tile is, its owner and the nearest town. It shares the dashboard's
connection (`dashboard.html?url=ws://host:9001&connect=1#world`), or draws the last snapshot in a
recorded `mqtt.log`. A route from `fleet/monthly` can be drawn over the map (its stops in order, joined
by straight lines, not along the track): pick it in the view's panel, press "Show on 3D map" in the
route's details, or click a station on the map (again for the next route through it). The line
highlighted in the routes or cargo views is drawn there too. Up to 512×512 the whole map is built in full detail. A bigger map has a
coarse mesh of the whole map (cells of up to 8×8 tiles, coloured by the mean of their tiles, so
towns, forest and water still show), and each 64×64-tile chunk near the camera is rebuilt with
cells of 4, 2 or 1 tiles, chosen from its distance so a cell stays about 9 pixels on screen. The
4- and 2-tile levels carry blocks as tall as the buildings under them and clumps for forest, so
towns grow in as you zoom rather than appear at once; chunk edges hang short skirts that hide the
cracks between levels, and a chunk only changes level once clearly past the threshold. A level
change cross-fades over 0.4 s: the old and new meshes take complementary pixels of a 4×4 dither
pattern (no transparency sorting needed), and the same happens to and from the global mesh. Chunks
are built a few per frame, nearest first. A 4096×4096 map loads in about 3 s.

### Detailed houses from OpenGFX

With `mqtt-test/house_models.js` next to it, the 3D view draws each original house type as a
textured 3D model made from its [OpenGFX](https://github.com/OpenTTD/OpenGFX) sprite (OpenGFX
is GPL v2, like OpenTTD), in all four climates and with the four colour variants the game picks
per tile. "Detailed houses (OpenGFX)" in the side panel switches back to plain blocks; without
the file the option is hidden. NewGRF houses get the model of the original house they substitute.

`mqtt-test/models/house_models.py` makes the file:

```bash
git clone --depth 1 https://github.com/OpenTTD/OpenGFX /tmp/opengfx
```

```bash
python3 mqtt-test/models/house_models.py /tmp/opengfx --preview /tmp/house-preview
```

It needs Python 3 with numpy and Pillow, and `cpp`. For each house type it reads from
`src/table/town_land.h` the sprite the finished house draws, with its bounding box and
recolouring, and from OpenGFX's `.pnml` files (read by `models/ogfx.py`) where that sprite is in
the PNG sheets. Then:

1. **Shape.** A box with a flat, gabled (ridge along x or y), hipped or truncated roof. A
   truncated roof slopes in from every wall to a flat top: a mansard, a flat roof with a pitched
   edge, or, when the top shrinks to a point, a pyramid or spire. Its footprint, wall height, ridge
   height and inset are searched so that its outline, drawn with the game's projection, best
   overlaps the sprite's opaque pixels (median overlap 0.90 intersection over union). Roofs are
   at most three units high per unit they step in (spires steeper), so a tall sprite is not
   fitted as an A-frame tent. Sprites that are not one convex building get up to three boxes
   fitted together when that is clearly better: the stadium's stands round its pitch, two tepees,
   a hotel with a lower wing, a stepped office tower and its spire, the railings round the
   shopping mall's car park. A tall part that is mostly green is a tree, drawn like the
   view's other trees: on two crossed upright quads, with its outline kept.
2. **Texture.** Each face the game's camera sees gets the sprite pixels it covers, so windows,
   doors and roof tiles stay where the artist drew them; where one part hides another, only the
   front one takes those pixels. The faces the game never shows (north-east and north-west) reuse
   the opposite face, a little darker. A roof slope the game shows only at a grazing angle has
   few pixels to stretch over it, so it takes the texture of the slope across the ridge, which
   faces the camera, shaded to the grazing slope's own brightness in the sprite.
3. **Ground.** The house's ground sprite (pavement, gardens, the stadium pitch) is unprojected
   onto the tile.

Heights keep the sprites' proportions: a unit of height is drawn 1 pixel tall, while a unit
across is about 2.45 pixels, so a model is 1/(16·√6) tiles per unit. The terrain is exaggerated
by the Height slider and the houses are not, so a house on a slope stands on a levelled
foundation. The textures sit in one 8-bit PNG atlas (about 460 kB), drawn with nearest-texel
sampling up close and mipmaps further away. Seen from afar, the blocks at the coarser levels of
detail take each model's roof colour and height. The weakest fits are the car-park railings
(overlap 0.56 to 0.66) and two arctic office towers (0.72). Some shapes boxes cannot follow are
only approximated: the toyland teapot is a low block, the stacked cubes of the modern office
building a tower with a pyramid roof. `--preview` writes the atlas, each house's fit, and
`gallery.html` to a directory: every model next to its sprite, from the game's view and the other
three sides, worst fits first.
`--houses 11,12,20-23` builds only those types, to try a change quickly.

### Textured land, trees, industries, stations, depots and objects from OpenGFX

With `mqtt-test/tile_models.js` next to it, the 3D view draws the rest of the map from OpenGFX
too, picking each tile's sprites as the game's drawing code does. "Textured land, trees and
industries (OpenGFX)" in the side panel switches back to plain colours and blocks; without the
file the option is hidden.

- **Ground.** Grass (by density), rough land (in the game's five variants), rocks, farm fields
  (by field type), snow or desert (by density) and water are textured with their flat ground
  sprite, unprojected onto the tile and laid over the terrain whatever its slope, and lit by the
  slope. Coasts, rivers flowing down a slope and tunnel entrances have the sprite of their slope,
  unprojected onto the slope itself. Canals have dikes along the edges and corners without water
  next to them, as `DrawWaterEdges` draws them; rivers have OpenGFX's banks there the same way, on
  the flat and down a slope, picked as OpenGFX does: river mouths at sea level, and in the arctic
  four levels of snow as a river nears and passes the snow line.
- **Rail and road.** Every combination of track pieces is composed as `DrawTrackBits` does (one
  combined sprite for a single piece or two parallel ones, else the junction ground with each piece
  over it); roads have grass verges, pavement for town roads, or snow above the snow line; level
  crossings get theirs too. Tram track on its own has its bed on grass; on a tile with road its
  rails are drawn over the road, as `DrawRoadOverlays` does, so track that leaves the road shows
  too. Signals stand where `DrawSignals` puts them (needs `rail_signals`), each with the sprites of
  its type, variant and light from `signal_data` (older snapshots: green electric block signals):
  the face-on sprite extruded into a solid about 0.7 units thick, turned to face the trains it
  controls, with the lamps on the front, a grey back, and sides coloured from the outline's edge.
  JGRPP's programmable and no-entry signals use JGRPP's own sprites (`media/baseset`).
- **Trees.** Each tree is its fully grown sprite on two crossed upright quads with its transparent
  pixels kept; the tile's hash picks the layout of sprites and positions as `DrawTreeTileOverlay`
  does.
- **Industries.** Every original industry tile is a textured model fitted to its sprite, like a
  house. Tiles whose sprite is mostly foliage (plantations, forests) stand upright as trees do.
  A NewGRF industry tile shows the original tile it substitutes. Needs `industry_gfx` in the
  snapshot; older ones keep blocks.
- **Stations, depots and objects.** Rail stations and waypoints, airports, bay and drive-through
  road stops, road waypoints, docks, buoys, train, road and ship depots, locks, transmitters,
  lighthouses, statues, owned land and company headquarters are built from the game's sprite
  layouts: the ground sprite, and each part fitted with a box in its bounding box. Parts the game
  draws in the owner's colour take that company's colour. Headquarters have their size from
  `hq_size` (older snapshots draw them medium-sized). Stations need `station_gfx`, airports
  `airport_gfx`, ship depots and locks `water_gfx`; older snapshots keep blocks.
- **Bridges.** Each middle tile is the sprite of its piece (as `CalcBridgePiece` picks it) on
  three planes, with see-through parts kept: the deck, the railing behind it and the side below
  it, and the near railing in front. The ramps rise over the head tile, and pillars stand where the
  bridge has them. Original rail and road bridges and aqueducts; a bridge type only a NewGRF has
  is drawn as a steel girder bridge, and a NewGRF that redraws an original type shows as the
  original. NewGRF houses show as the original house they substitute (the snapshot sends that);
  NewGRF objects keep a block, since there is nothing to stand in for them.

Seen from afar, the coarser levels of detail use each texture's and model's mean colour, so the
map looks the same as you zoom out. `mqtt-test/models/tile_models.py` makes the file, from the same
OpenGFX checkout as the houses (it uses `house_models.py` for the model fitting). It reads the
base set and the extra set (`ogfxe_extra.pnml`, for shores, airports, drive-through stops, road
waypoints, signals, trams, canals, locks and river banks), placing each extra block where OpenTTD
loads it (river banks are a NewGRF feature there, read from their `spriteset`s), and JGRPP's
programmable and no-entry signals from `media/baseset` (`progsignals.grf` is read with a small
GRF decoder):

```bash
python3 mqtt-test/models/tile_models.py /tmp/opengfx --preview /tmp/tile-preview
```

The atlas is 4096×4096 (an 8-bit PNG and a mask marking transparent and company-coloured texels,
about 1.2 MB together); the file is about 2.8 MB. Textures have 4 texels of border and the view
uses at most three mipmap levels, so tiles do not bleed into their neighbours in the atlas.

`run.sh` takes `MAP_BITS=<n>` to generate a 2ⁿ×2ⁿ map (generating 4096×4096 takes about three
minutes; give it time with `GEN_WAIT=240`), and sends `mqtt map` before saving, so a recording
ends with a current map. Large maps run slowly: 4096×4096 with three AIs reaches only a few
game months in two minutes at full speed on four cores.

## Vehicle heatmap: `vehicles/heatmap`

Where vehicles spend their time. The bridge counts every front vehicle on its tile at a fixed
interval (by default once a game day, scaled by JGRPP's day length factor; `mqtt heatmap <ticks>`
counts every so many ticks instead), and publishes the counts at each month start, then starts
again. Vehicles in a depot, stopped by their owner or crashed are not counted. Each count records
the vehicle's state:

- `loading`: loading or unloading at a station;
- `waiting`: standing still anywhere else: at a red signal, waiting for a path reservation,
  queuing for a road stop or a dock, broken down;
- `moving`: everything else, including aircraft circling an airport.

JSON with `date`, `tick`, `from_date` and `from_tick` (the first count of the period), `interval`
(ticks between counts), `ticks_per_day`, `samples` (how many times vehicles were counted),
`sample_us` (game thread time spent counting, in microseconds), `size_x`, `size_y`, `totals`
(per company and vehicle type the sum of counts while `moving`, `waiting` and `loading`, and the
number of `entries`) and the counts themselves: `entries` records, sorted by tile, in four
columns: `tile` (uint32, tile index, x fastest), `company` (uint8), `kind` (uint8: vehicle type in
bits 0–1, 0 train, 1 road, 2 ship, 3 aircraft; state in bits 2–3, 0 moving, 1 waiting, 2 loading)
and `count` (uint32), little endian, one column after the other, in `data` as in `map/tiles`
(`deflate+base64`, or `base64` without zlib). A count divided by `samples` is how many such
vehicles stood on the tile on average. The first message after connecting covers only part of
a month.

Counting is cheap: about 0.1 µs per vehicle per count. In a test run with about 120 vehicles,
counting daily took 0.5 ms of game thread time per month, and counting every 8 ticks (about 280
times a month) 2 ms. A vehicle covers several tiles between daily counts, so a short heatmap of
fast vehicles is grainy along lines; counting more often evens that out (in that run it filled
about 20% more tiles a month) at a proportional cost. A month's message was 4 to 6 kB.

The dashboard's Heatmap view (`dashboard.html#heatmap`) draws it over a grey minimap (from `map/tiles`), in the game's orientation, with
filters for vehicle type, state and company, a slider over the months of a recording (or all
months at once), a tooltip per tile, and a table of the busiest tiles. Maps over 1024 tiles a
side are drawn in cells of several tiles. `analyze.py` prints per month the counting time and the
average number of vehicles moving, waiting and loading, and the busiest tiles of the last month.

The 3D world view (`#world`) shows the same data on the 3D map ("Vehicle heatmap" in its side panel): the map is
greyed and darkened, and each tile with vehicles is coloured by how many stood there, with the same
filters, month slider and scale. It is drawn by the shader from one texture of a texel per tile
(maps over 4096 tiles a side get a texel per block of tiles), so it covers every level of detail
without rebuilding meshes. The texture's smaller mip levels keep the busiest texel of each block
instead of the average, so a busy road stays visible from far away. Hovering a tile adds how many
vehicles stood there and how much of that time they were moving, waiting or loading. It reads
`vehicles/heatmap` live or every month in a recorded log, and starts with the overlay on once there
is data (`dashboard.html?heat=0#world` starts with it off). Both views share one decoded copy of
the heatmaps and of the map.

## Industries: `industry/monthly`

Read from the industries themselves, so it works the same with the default industries and with
industry sets such as FIRS. Figures are for the last complete month, as in the industry window.

- `types`: per industry type on the map its `name`, `count` and the cargo labels it `produces`
  and `accepts`. Production chains can be read from these: a type that accepts what another produces
  is its next step.
- `cargos`: per cargo label the map's total `produced`, `transported` (picked up by any company) and
  `delivered` (accepted by industries; deliveries to towns are not included), how many industries
  produce it (`producers`, `producers_served`: with some transported) and accept it (`acceptors`,
  `acceptors_supplied`: with some delivered).
- `industries`: per industry its id, `type`, `name`, map position, `town`, production level
  (`prod_level`), per produced cargo `production`, `transported`, `waiting` (not yet moved to a
  station) and `rate`, per accepted cargo `delivered`, `waiting` (stockpiled, for industries that keep
  stock) and `last_accepted` (economy date), and `served_by`: stations that have a rating for one of its
  produced cargos.

A chain step is in use when an industry is supplied and its own output is carried on; `analyze.py`
lists these.

## Infrastructure sharing

JGRPP infrastructure sharing lets companies use each other's track, roads, docks and airports for a
fee. The game books the fees as their own expense types (sharing cost and sharing revenue).

- `economy/monthly`: `infrastructure_sharing` says which types are on (`rail`, `road`, `water`, `air`),
  and per company `sharing_ytd` has the fees it `paid` to and `received` from other companies this year,
  from the company's finances. Like `profit_ytd`, these are zero in the January snapshot.
- `fleet/monthly`: `sharing_fees` lists the fees paid since the previous fleet snapshot (the month
  before), one entry per paying `company`, `route` (`-1` for vehicles without orders), infrastructure
  `owner` and `station` (`-1` for track: trains pay per day on other companies' track), with the
  `station_name` and the amount `paid`. Vehicles pay at stations while loading there.

Trains pay only for track, never at stations: each day, `economy.sharing_fee[0]` per 1000 tonnes of train
for the time it ran on another company's track (default 100, so a 200-tonne passenger train pays about
7,000 a year if it spends the whole year on another company's line). Trains may also use other companies'
stations, waypoints and depots, and be bought in their depots. The script API supports all of this
through ordinary commands, but `AIStation.IsValidStation` and the vehicle and station lists only cover
the script's own company, so an AI finds other companies' lines from the map (see RailTestAI's open access).

The per-route figures are counted by the bridge as fees are paid, while it is connected, and are not
saved: fees paid before it connected are missing. They also differ slightly from the company totals,
which the game books in whole money per small fee, rounding with one fractional remainder per company.
A company whose cash is below its loan pays no fees unless `economy.sharing_payment_in_debt` is on.
Vehicles whose orders are not non-stop also stop, and pay, at other companies' stations they pass.

## Line-guide diagrams: `lines_export.py`

`mqtt-test/lines_export.py <mqtt.log or data.json> --out <folder>` writes one cargodist network
from a recording as line-guide documents: Markdown with YAML frontmatter, an area for the
network and a line per route, with each stop's figures (waiting cargo, rating, supply, planned
flow, the link to the next stop) as its section. It also writes a `track.json` describing the
network as a level: a segment per link, as long as the straight distance between its stations
(rail on ballast, road in the street), so strips get running distances and the site an "As built"
view. The format is the one Lumenburg's line guide uses (`tools/lines/` in that repository),
whose `build.py` draws them:

```bash
mqtt-test/lines_export.py mqtt-test/out/mqtt.log --out /tmp/lines
python3 <lumenburg>/tools/lines/build.py --docs /tmp/lines             # diagrams/*.svg
python3 <lumenburg>/tools/lines/build.py --docs /tmp/lines --out /tmp/site
```

That gives a route strip per line (stops, links labelled with monthly use and capacity, a
buffer at a rail terminus, a turning loop for a bus route, street running for road) and the
network's schematic overview. Options: `--network` (a link graph id or a station name in it;
default the network with the most stations), `--cargo` (default `PASS`), `--size` (the
overview's extent in grid units) and `--tile-metres` (OpenTTD has no real scale, so by
default a network is scaled to about 280 m across, the size of a Lumenburg level, which keeps
the site's to-scale view readable). The line guide puts every place at its own point, so a
station several lines call at is drawn as a point per line, close together, each labelled.

## Timetables and scheduled dispatch

Arrival and departure events carry the vehicle's lateness against its timetable, so the time
the timetable planned for each event is `tick - late`. For a vehicle on scheduled dispatch,
JGRPP measures lateness from its dispatch slot. Lateness only means something once the
timetable has started (`tt`).

Two server console commands, for test servers, set timetables up for AI companies; each
change is sent as a normal command on the company's behalf, so every client applies it:

- `company_setting <company-id> <setting> [<value>]` reads or changes a company setting,
  e.g. `company_setting 1 vehicle.auto_timetable_by_default 1`. Company ids are 1-based,
  as in `start_ai` and the company list. The two settings used for testing,
  `vehicle.auto_timetable_by_default` and `vehicle.auto_separation_by_default`, apply to
  vehicles built afterwards.
- `scheduled_dispatch <company-id> <period-days> [<departures>]` gives every route of the
  company that has no dispatch schedule yet one schedule at its first station:
  `<departures>` evenly spaced slots per period (default: one per vehicle on the route),
  a maximum delay of one slot spacing, and scheduled dispatch turned on. It skips routes
  that use auto-separation, because JGRPP does not allow both on one route.

## Threading

libmosquitto runs its own network thread (`mosquitto_loop_start`). Publishing from the
game thread is thread safe. Inbound messages are queued (capped at 1024) and handled on the
game thread from `NetworkBackgroundLoop()`, so they never touch game state concurrently.

## Measured

On a local broker, an MQTT → GameScript → MQTT round trip had a median of about 11 ms
(20 runs, max 20 ms). That is under one game tick.

## Echo GameScript used for testing

```squirrel
class MqttEcho extends GSController {
	function Start() {
		while (true) {
			while (GSEventController.IsEventWaiting()) {
				local e = GSEventController.GetNextEvent();
				if (e.GetEventType() == GSEvent.ET_ADMIN_PORT) {
					local data = GSEventAdminPort.Convert(e).GetObject();
					GSAdmin.Send({echo = data, tick = GSController.GetTick()});
				}
			}
			this.Sleep(1);
		}
	}
}
```

    mosquitto_sub -v -t 'openttd/#' &
    mosquitto_pub -t openttd/in/gamescript -m '{"ping":1}'

## Test harness: AI players on a sample map

`mqtt-test/` contains everything to repeat the test:

- `ai/BusTestAI`: a minimal original test AI that runs bus services inside towns
  (stops, depot, buses, adding buses to busy lines).
- All the test AIs give non-stop orders, so their vehicles only stop at the stations in their orders,
  and on start convert any stopping orders left in a savegame to non-stop.
- `ai/RailTestAI`: an original test AI for passenger rail main lines. A line runs through a chain
  of 3 to 5 towns roughly in a row: a terminus at each end, through stations between. It has 2, 3 or
  4 parallel tracks (AI setting `tracks`; 0 picks by the towns' size), each worked one way: double
  track (Up, Down); 3 tracks (Up fast, Down, Up slow); 4 tracks paired by use (Down fast, Up fast,
  Down slow, Up slow). Through stations have a platform on every track, so trains not calling run
  straight through; a terminus has dead-end platforms, a depot behind the first, and a ladder of
  crossovers so a train arriving on any track can leave on any track going back.
  - Signals: one-way path signals every 6 tiles on every track, entry and exit signals at every
    through platform and terminus throat, and path signals as starters at terminus platforms.
  - Services: local trains call everywhere; express trains, longer and faster, call at the ends and at
    the largest town between (with two or more between). Where a direction has two tracks, a waypoint
    outside each terminus keeps each service on its own fast or slow track. Trains are added while
    passengers pile up (up to three per track), and lost ones replaced.
  - A second line goes through a town of the first where it can, its station joined to the first
    line's, so passengers change trains there. Every station gets a feeder bus line to its town
    centre, its stop joined to the station.
  - Lines are named `<A>-<B> Local` and `<A>-<B> Express` (groups), stations `<Town> Central`.
  - Track follows a corridor search: one A* search per section moves a cross-section as wide as the
    line, so the tracks stay parallel, inner tracks turning earlier than outer ones; turns need enough
    straight run for every track to keep a tile between its curves. Where the way ahead is blocked
    (water, a valley, another railway including its own first line, houses, a road junction) it
    builds a set of parallel bridges, one per track, up to 12 tiles long, straight for a few tiles
    either side. No tunnels; level crossings over straight roads; curves on flat land only. A station site needs a straight run-out
    for all tracks. The whole line is planned and priced before anything is built; a tile that fails
    to build is avoided and the section searched again, and a line that can't be finished is removed.
  - Trains standing at the same tile outside a station at two monthly checks are logged as stuck
    (`OTTD_ARGS="-d script=4"`).
  - Open access: with rail infrastructure sharing on (`RAIL_SHARING=1`), once it has a line of its own
    it runs a service on another company's line each year, up to 2 (`<A>-<B> Open Access`). It finds
    other companies' rail depots on the map and follows their track (over bridges) to list the stations
    in the order a train meets them, buys a train in that company's depot sized to its platforms, and
    sends it non-stop to every station and back, serviced at that company's depots at both ends. A
    second train follows once every train of the service made money in its last full year. It
    pays the owner the rail sharing fee; with 3 rail companies every company pays and receives fees. A
    service ends, and its trains are sold, if the line's owner goes or sharing is turned off.
  - Its lines, stations and open access services are kept in the save, so it carries on from a loaded game.
- `ai/FreightTestAI`: an original test AI for freight and production chains, using only the script
  API's view of industries, so it works with any industry set. For each freight cargo it pairs an
  industry that produces it with one 20 to 70 tiles away that accepts it, puts a truck stop at both,
  joins them with its own road (A* over tiles, existing roads preferred, a tile that fails to build is
  avoided and the path searched again) and runs trucks refitted to the cargo, adding trucks while cargo
  piles up. Industries it delivers to become its preferred pickups once they produce (a chain step);
  for raw cargo it prefers cargos that feed a chain (taken from the industry types) and destinations
  that produce something industries accept. At most 6 links start from raw producers; up to 14 in all.
  A chain step whose cargo nothing accepts within 70 tiles may go up to 160 tiles: in FIRS a chain's next
  industry is often far away (a 512x512 Steeltown map has one blast furnace). On that map
  (`CFG=steeltown.cfg MAP_BITS=9 FREIGHT_AI=2`) the two companies run coal to a coke oven, coke to the blast
  furnace, pig iron to a basic oxygen furnace and its billets and slab to the mills, and scrap to an electric
  arc furnace; on the 256x256 map the steel industries are mostly out of reach of each other.
  Default road vehicles can be refitted to NewGRF cargos of their cargo class (bulk, liquid, piece goods),
  so it needs no vehicle set; at start it logs the freight cargos and marks those with no truck.
- `ai/SharingTestAI`: an original test AI for infrastructure sharing. It builds no stations: in up to
  three towns where another company has two drive-through bus stops, it builds a depot and runs three
  buses between them, so it pays road sharing fees at exactly those stops (`SHARING_AI=1`).
- `game/MqttEcho`: the echo GameScript above.
- `test.cfg`: sample map, 256x256 temperate starting 1990, generated from a fixed seed.
- `steeltown.cfg`: the same map settings with FIRS Industries 5 in its Steeltown economy
  (`CFG=steeltown.cfg`). FIRS 5.2.0, built from its source, is in `mqtt-test/newgrf/firs.grf`
  (GPL v2; where it comes from and how to rebuild it is in `mqtt-test/newgrf/README.md`). It is matched by
  its GRF id (`F1250009`), so FIRS 5 from BaNaNaS placed there under another name works too. All Steeltown
  freight cargos can be carried by the default trucks.
- `run.sh [seconds] [AIs] [seed]`: starts a local broker and a headless server, connects
  the bridge, starts the AIs, records all MQTT traffic to `mqtt-test/out/mqtt.log`,
  saves the map as `mqtt-test/save/sample_map.sav`, then prints a summary (`analyze.py`: messages,
  commands, monthly company figures and, from `industry/monthly`, cargo totals and the chain steps
  in use). It sends console commands one at a time: the dedicated server polls stdin for readiness
  but reads it through a buffered stream, so a line written together with the one before it used to
  wait for the next input (`game_speed` only took effect when the run ended).
- `sample_map.sav`: that map after 7 game months with 3 BusTestAI companies (seed 12345).
  Resume it with `LOAD=mqtt-test/sample_map.sav mqtt-test/run.sh`.
- `preview_data.py <mqtt.log or data.json> --out <file>`: cuts a recording down to what the dashboard
  draws (status, the monthly economy, fleet and cargo snapshots, vehicle events; `--industry` keeps
  `industry/monthly`). `--until <YYYY-MM-DD>` drops everything dated later, `--months <n>` keeps the last
  n snapshots. A `.json` name writes `[topic, payload]` pairs, as `lines_export.py` reads; any other name
  writes a log for the dashboard's "Load mqtt.log".
- `green_co_1969.json`: a sample from a player's save (Green & Co., 14 Aug 1969, day length 20; three
  companies, 76 routes, 376 vehicles), recorded with `ALLOW_MISSING_NEWGRF=1` as its 92 NewGRFs were not
  available. Only the 1 Sep 1969 snapshot and the first days' vehicle events are kept
  (`--until 1969-09-01`): after that its vehicles had stopped.
- `preview/data.json`: the recording the GitHub Pages site replays (`.github/workflows/pages.yml`
  publishes `dashboard.html` in preview mode on each push to `jgrpp` that touches it). Preview mode
  can also be tried locally: `dashboard.html?replay=<url of a .json recording>`.

Options for `run.sh`, as environment variables:

- `VEHICLE_EVENTS=1`: turn on vehicle arrive/depart events.
- `HEATMAP=<off|daily|ticks>`: how often vehicles are counted for `vehicles/heatmap` (default daily).
- `SPEED=<percent>`: game speed, sent to the server's `game_speed` console command.
  `SPEED=0` runs as fast as possible: about 270x normal on a 4-core container with 3 AIs,
  so `SPEED=0 mqtt-test/run.sh 60` covers about 22 game years. At normal speed one game
  month is about one real minute.
- `LOAD=<savegame>`: resume a saved map instead of generating one. A save written while paused
  is unpaused.
- `ALLOW_MISSING_NEWGRF=1`: with `LOAD`, load a save even if some of its NewGRFs are not present.
  It sets `OPENTTD_ALLOW_MISSING_NEWGRF` for the server, which then loads the save as single player
  does, with the missing NewGRFs disabled, and without the error pause that a dedicated server can't
  leave. Clients can't join such a server, and vehicles, cargos and industries from the missing
  NewGRFs may stop working: the first monthly snapshot is the one to trust.
- `SAVE_NAME=<name>`: name of the save written at the end (default `sample_map`).
- `CARGODIST=<manual|asymmetric|symmetric>`: distribution type for passengers and mail
  (default `symmetric`), set before the AIs start.
- `RAIL_AI=<n>`: add n RailTestAI companies after the bus AIs. `RAIL_TRACKS="<n> ..."` sets each
  company's tracks per line in turn (2, 3, 4, or 0 for by town size; default 0). With rail AIs, scripts
  get `script.script_max_opcode_till_suspend` 100000 (`SCRIPT_OPCODES`) so the corridor searches
  take game weeks rather than months, and `station.station_spread` is 20 so interchange stations can
  be joined. Planning takes game months: use `SPEED=0` to see the lines run. On the sample map (seed
  12345), `RAIL_AI=3 RAIL_TRACKS="2 3 4" SPEED=0` gives, in 100 seconds, five lines: two double-track
  lines out of Lontborough (to Mardhattan and to Dronfingfield), two 3-track lines meeting at
  Breningwell (from Findington and from Tudingville) and a 4-track Lontborough - Brenfingley - Senley
  line that crosses the first company's line and a river on sets of four bridges.
- `RAIL_SHARING=1`: with `RAIL_AI`, turn on rail infrastructure sharing and
  `economy.sharing_payment_in_debt`, so the rail companies run open access trains on each other's lines
  and pay track fees (`RAIL_SHARING_FEE=<money per day per 1000 tonnes>`, default 25; at the game's
  default of 100 most open access trains lose money). On the sample map with
  `RAIL_AI=3 RAIL_TRACKS="2 3 4" RAIL_SHARING=1 SPEED=0` each company serves the other two's lines by
  1995, every company pays and receives fees, and 5 of the 6 services make money (2 trains each); the
  short 2-station Findington - Munthill City service does not.
- `TIMETABLE=1`: the AI companies get automatic timetables. Companies 1 and 2 also get
  auto-separation; company 3 uses scheduled dispatch instead (`scheduled_dispatch 3`,
  sent three times during the run as it opens routes; `DISPATCH_DAYS=<period>`, default 30).
  The AIs are started while the game is paused so these settings are in place before they
  build anything.
- `FREIGHT_AI=<n>`: add n FreightTestAI companies after the others.
- `SHARING_AI=1`: turn on road infrastructure sharing and `economy.sharing_payment_in_debt` (the
  test AIs take their full loan, so they would pay no fees otherwise), and add a SharingTestAI company
  after the others. It starts its lines once the other companies have bus stops.
- `CARGODIST_FREIGHT=<manual|asymmetric|symmetric>`: distribution type for all other cargos
  (`linkgraph.distribution_default`); left as configured (manual) when unset.
- `CFG=<file>`: another config next to `test.cfg`, e.g. `CFG=steeltown.cfg`.
- `OTTD_ARGS`: extra arguments for openttd, e.g. `OTTD_ARGS="-d script=4"` to see AI logs.

## Fast-forward: `game_speed`

`game_speed [<percent>]` (server console, server only) sets the game speed: `100` is
normal, `0` is as fast as possible, other values are percentages (at least 10). It is
meant for test servers: connected clients may not keep up and can be dropped, and the
command warns when clients are connected. The setting is not saved, and starting or
loading a game resets it to 100.

## Dashboard

`mqtt-test/dashboard.html` is a single-file dashboard, opened directly in a browser. A tab bar
switches between its views, each with its own address so it can be bookmarked or shared, and the
keys 1–7 do the same: Overview (`#overview`: summary tiles, charts and the best and worst routes),
Routes (`#routes`, or `#routes/<route id>` for one route), Cargo (`#cargo`), Companies
(`#companies`), Events (`#events`), Heatmap (`#heatmap`) and 3D world (`#world`). One connection or replayed log feeds
them all. The views link to each other: summary tiles and overview routes open their view, a route
can be shown on the 3D map, a station clicked in 3D selects its route, and commands in the event
feed (⌖) fly the 3D view to the tile they were built on.

- **Live**: connects to the broker over MQTT-over-WebSockets (`mqtt-test/mosquitto.conf`
  listens on port 9001, which `run.sh` uses when it starts the broker). Enter the URL and
  topic prefix and press Connect, or open `dashboard.html?url=ws://host:9001&prefix=openttd&connect=1`.
  The MQTT client library (mqtt.js, MIT) is loaded from unpkg.com when connecting.
- **Replay**: "Load mqtt.log" reads a log written by `run.sh`.

It shows the game date, company and vehicle counts, total money and command count;
a sortable routes table (vehicles, profit this year, last year and lifetime, profit per vehicle,
average load, timetable mode, share of timetabled departures on time, and infrastructure sharing fees
paid this year when the log has them); for the selected route a string diagram over the last 30, 90 or 180 days with
hover details per stop, load and revenue per stop, a profitability table per vehicle and,
when the log has them, the infrastructure sharing fees the route paid this year per owner and station.
The companies table adds sharing fees paid and received this year, an "Infrastructure sharing" tile shows
which types are on and the fees paid this year, and "Sharing fees by line" lists the lines that paid the
most, who they paid and where.
For timetabled routes the string diagram adds a dashed line per vehicle where the timetable
had it, and markers for scheduled dispatch slots; the stops table adds the timetabled travel
and wait times and, per stop, the share of departures within a day of the timetable and
the mean lateness. With cargodist data, the route detail adds a load profile: the route's stops in order, a bar per
link to the next stop (capacity, use coloured as in the game's link graph overlay, and planned
flow), and the cargo waiting under each stop; the stops table shows the same per link. A cargo
networks card lists the connected networks of each cargo, most stuck first (a link over 80%
used, then by cargo waiting). For the selected one (by default the selected route's) it shows
a subway map: the network's routes drawn schematically, with no scale, each station once (an
interchange as one ringed symbol), links at 45° steps in roughly their real direction, stops
evenly spaced (rail two steps, bus one), lines sharing a link side by side, and rail drawn
thicker than bus; "Download SVG" saves it as a standalone file. It can also show where cargo
goes, as a matrix of planned monthly flow from each origin to each destination, or a
geographic map drawn as in the game's isometric view, with tables of its links and stations.
A company filter (on the routes table and the network card) narrows the routes and networks to
one company's, and a line picker steps through that company's lines (or everyone's) with ◀ ▶.
The picked line, a route selected in the routes table, or a line clicked on the subway map or its
legend is highlighted: on the subway map it is drawn on top and everything else fades; on the
geographic map the view zooms to it ("Show whole network" zooms back out) and it is drawn as a
glowing road with a lane each way, its colour shading along the round trip, its stops numbered
in order, and its vehicles on it where they are, from vehicle events: since its last arrival a
vehicle is a ring at that stop, since its last departure a dot (with a tail showing its heading)
partway to the next stop, by the time since it left over the leg's usual time (median of the
last trips seen on that leg, else cargodist's average travel time, else the timetable), held
short of the stop when overdue; hovering one gives these figures. Live, dots move on between
messages at the server's measured tick rate (for up to 3 s without news); a replay shows the
last recorded moment. Without vehicle events the vehicles are pulses evenly spaced along the
route, one round trip taking 0.15 s per game day of cargodist's average travel times (3 to 15 s).
The course is straight from stop to stop, since the bridge does not send the track's path.
With vehicle events the subway map shows every line's vehicles the same way, each on its own
line's course (a rail line's way back to its first stop retraces its stops), faded with their
line when another line is highlighted; hovering one gives its figures and clicking it
highlights its line. "Download SVG" leaves the vehicles out.
The geographic map shows them too: the highlighted route's on its road as above, every other
route's as smaller dots in its company's colour on the link for their direction of travel
(faded when outside the highlight or the selected company). Motion
stops when the system asks for reduced motion. In the flow matrix its stations are marked. The map follows the line to its network, and the route detail shows it. Further:
charts of money, vehicles and last-quarter income per company over time; command counts
by type; a table of the latest monthly snapshot; and an event feed with filters.
Charts are plain SVG, follow light and dark mode, and have hover tooltips.
The broker config allows anonymous access and is for local testing only.
AIs and NewGRFs from BaNaNaS can be used too (`start_ai <name>`, `mqtt-test/newgrf/`), but
downloading them needs the content service on TCP port 3978, which the cloud environment's
HTTPS-only proxy cannot carry, even with `content.openttd.org` allowed. The BaNaNaS API
(`bananas-api.openttd.org`) is reachable for package details, but the download mirror only accepts
the content ids that the TCP service hands out. On a machine with normal internet access, download
in the game's online content window and copy the file into `mqtt-test/ai/` or `mqtt-test/newgrf/`.
