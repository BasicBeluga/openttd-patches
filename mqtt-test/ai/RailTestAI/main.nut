/*
 * RailTestAI: a passenger rail AI for MQTT testing, building multi-track main lines with
 * express and local services, signals, and feeder buses.
 *
 * A line runs through a chain of 3 to 5 towns: a terminus at each end and through stations in
 * the towns between. It has 2, 3 or 4 parallel tracks (the "tracks" AI setting; 0 picks by the
 * towns' size), each worked in one direction only:
 *
 *   2 tracks: Up, Down                                  (double track)
 *   3 tracks: Up fast, Down, Up slow                    (a third track for the busier direction)
 *   4 tracks: Down fast, Up fast, Down slow, Up slow    (paired by use)
 *
 * "Up" is from the first town of the chain to the last. Through stations have a platform on every
 * track, so trains not calling there run straight through. A terminus has a dead-end platform per
 * track, a depot behind its first platform and a ladder of crossovers in its throat, so a train
 * arriving on any track can reverse out onto any track going the other way.
 *
 * Signals: one-way path signals every SIGNAL_GAP tiles along each track, at both ends of every
 * through platform and where the tracks enter a terminus; path signals at the end of terminus
 * platforms. Trains reserve their way through the crossovers.
 *
 * Services: local trains call at every station; express trains call at the ends and at the largest
 * town between them, and are longer and faster. Where one direction has two tracks, each service
 * is kept on its own (fast or slow) track by a waypoint just outside the terminus it leaves from.
 * More trains are added when passengers pile up at the line's stations.
 *
 * After the first line, a second one is built; where it reaches a town the first line serves, its
 * station is joined to the first line's, so passengers change trains there. Every station gets a
 * feeder bus line to its town centre, with the bus stop joined to the rail station, so cargodist
 * routes passengers town centre -> bus -> train -> train -> bus.
 *
 * With rail infrastructure sharing on, it also runs open access trains on other companies' lines,
 * found by following their track from their depots, paying them the rail sharing fee (see TryOpenAccess).
 *
 * Track is laid along a corridor search: one A* search per section moves a cross-section as wide
 * as the line (orthogonal steps, parallel bridges over whatever blocks the way, no tunnels, level
 * crossings over straight roads, curves on flat land), and every track is derived from it, inner tracks turning earlier than
 * outer ones (see FindCorridor). The whole line is planned and priced before anything is built.
 */

const PLATFORM_LEN = 4;
const SIGNAL_GAP = 6;
const MAX_LINES = 2;
const MIN_STOP_GAP = 16;   // least distance between two stations of a line
const NODES = 60000;        // A* nodes per section
const MAX_BRIDGE = 12;      // longest bridge, in tiles from head to head

/* Services; a track's service 0 is used by both. */
const MAX_OPEN = 2;         // open access services, one a year while rail sharing is on
const OPEN_TRAINS = 2;      // trains per open access service on another company's line
const LOCAL = 1;
const EXPRESS = 2;

class RailTestAI extends AIController {
	rail_type = null;
	road_type = null;
	pax = null;
	lines = null;        // see BuildLine for the fields; saved with the game
	feeders = null;      // [{ station, a, b, depot, vehicles }]
	tried = null;        // "town-town" chains tried
	blocked = null;      // tiles the pathfinder must avoid (failed builds)
	reserved = null;     // tiles planned for the line being built
	mine = null;         // track laid for the path being rebuilt, reusable by its retries
	tinfo = null;        // tile kind cache for the pathfinder (see TileKind)
	built = null;        // tiles built for the line being built, to clear if it fails
	next_manage = 0;
	next_line = 0;
	stopped = null;      // train -> tile, for trains found standing outside a station at the last check
	overlap = null;      // a tile the tracks of the last corridor found would both use
	bridges = null;      // bridge head -> other head, for the line being planned (both ways)
	bridge_ok = null;    // cache for CanBridge
	pf_nodes = 0;        // nodes searched by the last FindCorridor that failed
	open = null;         // open access services on other companies' lines (see TryOpenAccess); saved
	next_open = 0;
	selling = null;      // trains of ended open access services, sent to a depot to be sold

	constructor() {
		this.lines = [];
		this.open = [];
		this.selling = {};
		this.feeders = [];
		this.tried = {};
		this.blocked = {};
		this.reserved = {};
		this.mine = {};
		this.tinfo = {};
		this.built = [];
		this.stopped = {};
		this.bridges = {};
		this.bridge_ok = {};
	}
}

/* ---------- helpers ---------- */

function RailTestAI::Abs(v) { return v < 0 ? -v : v; }
function RailTestAI::D(dx, dy) { return AIMap.GetTileIndex(dx, dy); }
/* Offsets of the four orthogonal directions: 0 = +x, 1 = -x, 2 = +y, 3 = -y. */
function RailTestAI::DirOffset(d) { return [this.D(1, 0), this.D(-1, 0), this.D(0, 1), this.D(0, -1)][d]; }
function RailTestAI::Opposite(d) { return [1, 0, 3, 2][d]; }
/* The direction 90 degrees to the left of d, the same way round for every d. */
function RailTestAI::Left(d) { return [2, 3, 1, 0][d]; }
function RailTestAI::IsXDir(d) { return d < 2; }
function RailTestAI::InMap(t) {
	local x = AIMap.GetTileX(t), y = AIMap.GetTileY(t);
	return x > 1 && y > 1 && x < AIMap.GetMapSizeX() - 2 && y < AIMap.GetMapSizeY() - 2;
}
function RailTestAI::XY(t) { return AIMap.GetTileX(t) + "," + AIMap.GetTileY(t); }

/* The direction of the larger step from tile a to tile b. */
function RailTestAI::DirTowards(a, b)
{
	local dx = AIMap.GetTileX(b) - AIMap.GetTileX(a), dy = AIMap.GetTileY(b) - AIMap.GetTileY(a);
	return this.Abs(dx) >= this.Abs(dy) ? (dx >= 0 ? 0 : 1) : (dy >= 0 ? 2 : 3);
}

/* Direction of a straight, non-junction road tile: 0 for x, 2 for y, or null. */
function RailTestAI::RoadAxis(t)
{
	local dx = this.D(1, 0), dy = this.D(0, 1);
	local x1 = AIRoad.AreRoadTilesConnected(t, t + dx), x2 = AIRoad.AreRoadTilesConnected(t, t - dx);
	local y1 = AIRoad.AreRoadTilesConnected(t, t + dy), y2 = AIRoad.AreRoadTilesConnected(t, t - dy);
	if (x1 && x2 && !y1 && !y2) return 0;
	if (y1 && y2 && !x1 && !x2) return 2;
	return null;
}

/*
 * After a command failed: wait and say to try again if it failed for want of money (borrowing
 * first) or because a vehicle was in the way, a limited number of times.
 */
function RailTestAI::Again(n)
{
	local err = AIError.GetLastError();
	if (err == AIError.ERR_NOT_ENOUGH_CASH && n < 30) {
		AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
		this.Sleep(74 * 2);
		return true;
	}
	if (err == AIError.ERR_VEHICLE_IN_THE_WAY && n < 20) { this.Sleep(10); return true; }
	return false;
}

/* Track from tile a through t to tile b (a and b need not have track), unless it is there already. */
function RailTestAI::Rail(a, t, b)
{
	for (local n = 0; ; n++) {
		if (AIRail.AreTilesConnected(a, t, b)) return true;
		if (AIRail.BuildRail(a, t, b)) { this.built.append(t); return true; }
		if (!this.Again(n)) return false;
	}
}

/* A rail bridge from head a to head b, unless it is there already. */
function RailTestAI::Bridge(a, b)
{
	if (AIBridge.IsBridgeTile(a) && AIBridge.GetOtherBridgeEnd(a) == b) return true;
	local type = this.BridgeType(AIMap.DistanceManhattan(a, b) + 1);
	if (type == null) return false;
	for (local n = 0; ; n++) {
		if (AIBridge.BuildBridge(AIVehicle.VT_RAIL, type, a, b)) { this.built.append(a); return true; }
		if (!this.Again(n)) return false;
	}
}

/* A signal on t for trains coming from the neighbouring tile `from`. */
function RailTestAI::Signal(t, from, type)
{
	for (local n = 0; ; n++) {
		if (AIRail.GetSignalType(t, from) != AIRail.SIGNALTYPE_NONE) return true;
		if (AIRail.BuildSignal(t, from, type)) return true;
		if (!this.Again(n)) return false;
	}
}

/* True if tile t has exactly one piece of track, so a signal can go on it. */
function RailTestAI::IsSingleTrack(t)
{
	if (!AIRail.IsRailTile(t) || AIRail.IsLevelCrossingTile(t)) return false;
	local tr = AIRail.GetRailTracks(t);
	return tr != AIRail.RAILTRACK_INVALID && tr != 0 && (tr & (tr - 1)) == 0;
}

/* ---------- track layouts ---------- */

/* The tracks of a line with n tracks, from right to left looking up the line: [up?, service]. */
function RailTestAI::Layout(n)
{
	if (n == 2) return [[true, 0], [false, 0]];
	if (n == 3) return [[true, EXPRESS], [false, 0], [true, LOCAL]];
	return [[false, EXPRESS], [true, EXPRESS], [false, LOCAL], [true, LOCAL]];
}

/* True if one direction has more than one track, so each service needs a waypoint to keep to its own. */
function RailTestAI::SplitDirection(n, up)
{
	local count = 0;
	foreach (row in this.Layout(n)) if (row[0] == up) count++;
	return count > 1;
}

/* ---------- pathfinding ---------- */

/*
 * What the pathfinder may do with tile t: -1 nothing; 100 + axis a level crossing over a straight
 * road along axis (0 or 2); otherwise lay track, the value being the tile's slope. Cached.
 */
function RailTestAI::TileKind(t)
{
	if (t in this.tinfo) return this.tinfo[t];
	local k = -1;
	if (this.InMap(t)) {
		local slope = AITile.GetSlope(t);
		if (AITile.IsSteepSlope(slope)) {
			k = -1;
		} else if (AIRoad.IsRoadTile(t)) {
			if (!AIRoad.IsRoadStationTile(t) && !AIRoad.IsRoadDepotTile(t) && !AIRail.IsRailTile(t) && slope == AITile.SLOPE_FLAT) {
				local axis = this.RoadAxis(t);
				if (axis != null) k = 100 + axis;
			}
		} else if (AITile.IsBuildable(t)) {
			k = slope;
		}
	}
	this.tinfo[t] <- k;
	return k;
}

/* Cost of entering tile t moving in direction d, or null if impassable. */
function RailTestAI::StepCost(t, d)
{
	if ((t in this.blocked) || (t in this.reserved)) return null;
	if (t in this.mine) return 1; // our own track from an earlier attempt at this section
	local k = this.TileKind(t);
	if (k < 0) return null;
	if (k >= 100) {
		/* Level crossing: only crossing the road at a right angle. */
		if (this.IsXDir(k - 100) == this.IsXDir(d)) return null;
		return 6;
	}
	if (k == AITile.SLOPE_FLAT) return 1;
	local along = this.IsXDir(d) ? (k == AITile.SLOPE_NE || k == AITile.SLOPE_SW) : (k == AITile.SLOPE_NW || k == AITile.SLOPE_SE);
	return along ? 2 : 4;
}

/* Cost of moving the corridor's cross-section (n tiles, from t to its left) onto t in direction d, or null. */
function RailTestAI::SectionCost(t, d, n)
{
	local lo = this.DirOffset(this.Left(d));
	local c = 0;
	for (local k = 0; k < n; k++) {
		local s = this.StepCost(t + lo * k, d);
		if (s == null) return null;
		c += s;
	}
	return c;
}

/* A tile where a track turns: it must take a curve (flat, no road), if it is not ours already. */
function RailTestAI::CanCurve(t)
{
	if (t in this.mine) return true;
	if ((t in this.blocked) || (t in this.reserved)) return false;
	return this.TileKind(t) == AITile.SLOPE_FLAT;
}

/*
 * Whether the corridor of n tracks can turn at tile c (of its right-hand track) from direction d
 * to nd. Inner tracks turn earlier and outer ones later: track k turns at c + k * (left of d)
 * - k * d on a left turn, + k * d on a right turn. On a right turn the outer tracks run into the
 * square ahead of c, which the cross-sections do not cover, so it is checked here.
 */
function RailTestAI::CanTurn(c, d, nd, n)
{
	local fwd = this.DirOffset(d), lo = this.DirOffset(this.Left(d));
	local left = nd == this.Left(d);
	for (local k = 0; k < n; k++) {
		if (!this.CanCurve(c + lo * k + fwd * (left ? -k : k))) return false;
	}
	if (!left) {
		for (local s = 1; s < n; s++) for (local j = 1; j < n; j++) {
			local t = c + fwd * s + lo * j;
			if (this.StepCost(t, d) == null) return false;
		}
	}
	return true;
}

/* The fastest rail bridge for a span of len tiles (heads included), or null. */
function RailTestAI::BridgeType(len)
{
	local list = AIBridgeList_Length(len);
	if (list.IsEmpty()) return null;
	list.Valuate(AIBridge.GetMaxSpeed);
	list.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	return list.Begin();
}

/*
 * Whether n parallel bridges can carry the corridor from head s to head e (moving in direction d),
 * one per track, track k's bridge k tiles to the left. Cached for a line's planning.
 */
function RailTestAI::CanBridge(s, e, d, n)
{
	local key = (s * 4 + d) * 64 + AIMap.DistanceManhattan(s, e);
	if (key in this.bridge_ok) return this.bridge_ok[key];
	local ok = true;
	local type = this.BridgeType(AIMap.DistanceManhattan(s, e) + 1);
	if (type == null) ok = false;
	local lo = this.DirOffset(this.Left(d)), fwd = this.DirOffset(d);
	for (local k = 0; k < n && ok; k++) {
		local a = s + lo * k, b = e + lo * k;
		foreach (h in [a, b]) {
			if ((h in this.blocked) || (h in this.reserved)) { ok = false; break; }
			local kind = this.TileKind(h);
			if (kind < 0 || kind >= 100) { ok = false; break; }
		}
		/* Not over track planned for this line, which is not built yet. */
		for (local t = a + fwd; ok && t != b; t += fwd) if (t in this.reserved) ok = false;
		if (ok) {
			local test = AITestMode();
			ok = AIBridge.BuildBridge(AIVehicle.VT_RAIL, type, a, b);
		}
	}
	this.bridge_ok[key] <- ok;
	return ok;
}

/*
 * A* for a corridor of n parallel tracks, from the right-hand track's `start` (entered moving in
 * direction start_dir) to its `goal` (arriving moving in goal_dir); the other tracks lie to its
 * left. State: tile, direction, tiles run since the last turn (capped), and which way that turn
 * went (0 none, 1 left, 2 right). Turns need room so every track keeps at least a tile between
 * its curves:
 *   left turn first:         n tiles from the start
 *   left after a left turn:  2n tiles (inner track k has 2k fewer, and needs 2 for a U-turn)
 *   right after a right:     2 tiles
 *   at the goal after left:  n tiles
 * Where the way straight on is blocked (water, a railway, houses, a road junction) the corridor
 * may bridge it: n parallel bridges up to MAX_BRIDGE tiles long. A bridge starts at least n tiles
 * after a turn, so the inner tracks have finished their curves, and the corridor runs n + 1 tiles
 * straight after it (turn state 3) before turning again.
 * Returns [tiles, dirs] for the right-hand track (dirs[i]: direction moved into tiles[i]; the tiles
 * under a bridge included), or null. Bridges found are added to this.bridges for every track.
 */
function RailTestAI::FindCorridor(start, start_dir, goal, goal_dir, n, max_nodes)
{
	this.pf_nodes = 0;
	if (this.SectionCost(start, start_dir, n) == null || this.SectionCost(goal, goal_dir, n) == null) return null;
	local cap = 2 * n;
	local queue = AIPriorityQueue();
	local best = {};
	local came_from = {};
	local k0 = ((start * 4 + start_dir) * 16) * 4;
	best[k0] <- 0;
	came_from[k0] <- null;
	queue.Insert(k0, AIMap.DistanceManhattan(start, goal) * n);
	local nodes = 0;
	while (!queue.IsEmpty() && nodes < max_nodes) {
		local k = queue.Pop();
		local lt = k % 4, run = (k / 4) % 16, d = (k / 64) % 4, t = k / 256;
		nodes++;
		if (t == goal) {
			local chain = [];
			for (local c = k; c != null; c = came_from[c]) chain.insert(0, c);
			local tiles = [], dirs = [];
			foreach (c in chain) {
				local ct = c / 256, cd = (c / 64) % 4;
				if (tiles.len() > 0 && AIMap.DistanceManhattan(tiles.top(), ct) > 1) {
					/* A bridge from the tile after the last one to ct, for every track. */
					local fwd = this.DirOffset(cd), lo = this.DirOffset(this.Left(cd));
					local head = tiles.top() + fwd;
					for (local r = 0; r < n; r++) {
						this.bridges[head + lo * r] <- ct + lo * r;
						this.bridges[ct + lo * r] <- head + lo * r;
					}
					for (local u = head; u != ct; u += fwd) { tiles.append(u); dirs.append(cd); }
				}
				tiles.append(ct);
				dirs.append(cd);
			}
			return [tiles, dirs];
		}
		local g = best[k];
		foreach (nd in [d, this.Left(d), this.Opposite(this.Left(d))]) {
			local nrun = run + 1, nlt = lt;
			if (nd != d) {
				local left = nd == this.Left(d);
				local need = lt == 3 ? n + 1 : (left ? (lt == 1 ? cap : (lt == 0 ? n : 1)) : (lt == 2 ? 2 : 1));
				if (run < need || this.TileKind(t) >= 100) continue;
				if (!this.CanTurn(t, d, nd, n)) continue;
				nrun = 1;
				nlt = left ? 1 : 2;
			}
			if (nrun > cap) nrun = cap;
			local nt = t + this.DirOffset(nd);
			if (nt == goal && (nd != goal_dir || (nlt == 1 && nrun < n))) continue;
			local c = this.SectionCost(nt, nd, n);
			if (c == null) continue;
			if (nd != d) c += 3 * n;
			local moves = [[nt, nrun, nlt, c]];
			local fwd = this.DirOffset(d);
			if (nd == d && nt != goal && run >= (lt == 0 ? 0 : n) && this.SectionCost(nt + fwd, d, n) == null) {
				/* Blocked after nt: the shortest bridge from nt over it. */
				for (local len = 2; len <= MAX_BRIDGE; len++) {
					local e = nt + fwd * len;
					if (e == goal || !this.InMap(e)) break;
					if (!this.CanBridge(nt, e, d, n)) continue;
					moves.append([e, 0, 3, c + n * (3 * len + 10)]);
					break;
				}
			}
			foreach (m in moves) {
				local nk = ((m[0] * 4 + nd) * 16 + m[1]) * 4 + m[2];
				local ng = g + m[3];
				if ((nk in best) && best[nk] <= ng) continue;
				best[nk] <- ng;
				came_from[nk] <- k;
				/* A little greedy: fewer nodes, paths a little longer than the cheapest. */
				queue.Insert(nk, ng + AIMap.DistanceManhattan(m[0], goal) * n * 2);
			}
		}
	}
	this.pf_nodes = nodes;
	return null;
}

/*
 * The tiles of every track of a corridor, from its right-hand track's tiles and directions: track
 * k is offset k tiles to the left, turning k tiles earlier on left turns and later on right turns.
 * Returns an array of n tile lists, or null if the tracks would overlap; then this.overlap is
 * the first tile used twice.
 */
function RailTestAI::CorridorTracks(found, n)
{
	this.overlap = null;
	local tiles = found[0], dirs = found[1];
	local last = tiles.len() - 1;
	local rows = [tiles];
	local used = {};
	foreach (t in tiles) {
		if (t in used) { this.overlap = t; return null; }
		used[t] <- true;
	}
	for (local k = 1; k < n; k++) {
		local row = [];
		local d = dirs[0];
		local cur = tiles[0] + this.DirOffset(this.Left(d)) * k;
		row.append(cur);
		/* Corners where the right-hand track turns, then the goal. */
		for (local i = 0; i <= last; i++) {
			local end;
			local nd = i < last ? dirs[i + 1] : d;
			if (i < last && nd == d) continue;
			if (i == last) {
				end = tiles[i] + this.DirOffset(this.Left(d)) * k;
			} else {
				local left = nd == this.Left(d);
				end = tiles[i] + this.DirOffset(this.Left(d)) * k + this.DirOffset(d) * (left ? -k : k);
			}
			for (local steps = 0; cur != end; steps++) {
				if (steps > 4 * AIMap.GetMapSizeX()) return null;
				cur += this.DirOffset(d);
				row.append(cur);
			}
			d = nd;
		}
		foreach (t in row) {
			if (t in used) { this.overlap = t; return null; }
			used[t] <- true;
		}
		rows.append(row);
	}
	return rows;
}

/*
 * Plan the tracks of the section between station blocks a and b: their tiles, reserved for the
 * line. Returns an array of a.n tile lists (right to left) or null.
 */
function RailTestAI::PlanSection(a, b)
{
	local n = a.n;
	for (local r = 0; r < n; r++) {
		foreach (t in [this.Port(a, true, r), this.Port(b, false, r)]) if (t in this.reserved) delete this.reserved[t];
	}
	/*
	 * The search does not see the corridor's own earlier tiles, so a route can loop over itself:
	 * then the tile where its tracks would meet is kept out and the search tried again.
	 */
	local rows = null, found = null, kept_out = [];
	for (local attempt = 0; attempt < 4 && rows == null; attempt++) {
		found = this.FindCorridor(this.Port(a, true, 0), a.al, this.Port(b, false, 0), b.al, n, NODES);
		if (found == null) break;
		rows = this.CorridorTracks(found, n);
		if (rows == null) {
			this.blocked[this.overlap] <- true;
			kept_out.append(this.overlap);
		}
	}
	foreach (t in kept_out) delete this.blocked[t];
	if (found != null && rows == null) AILog.Info("Tracks of the route found would overlap");
	for (local r = 0; r < n; r++) {
		foreach (t in (rows == null ? [this.Port(a, true, r), this.Port(b, false, r)] : rows[r])) this.reserved[t] <- true;
	}
	return rows;
}

/* Lay track along the path; returns true, or blocks the failing tile and returns false. */
function RailTestAI::BuildPath(path, from_end, to_end)
{
	for (local i = 0; i < path.len(); i++) {
		local prev = i == 0 ? from_end : path[i - 1];
		local next = i == path.len() - 1 ? to_end : path[i + 1];
		if (path[i] in this.bridges) {
			local e = this.bridges[path[i]];
			local j = i + AIMap.DistanceManhattan(path[i], e);
			if (j < path.len() && path[j] == e) {
				if (this.Bridge(path[i], e)) {
					/* Only the heads are ours: what the bridge passes over (even our own earlier
					 * line) must not be reused, or taken up if this attempt is undone. */
					this.mine[path[i]] <- true;
					this.mine[e] <- true;
					i = j;
					continue;
				}
				AILog.Info("Bridge failed at " + this.XY(path[i]) + ": " + AIError.GetLastErrorString());
				this.blocked[path[i]] <- true;
				return false;
			}
		}
		if (this.Rail(prev, path[i], next)) { this.mine[path[i]] <- true; continue; }
		AILog.Info("Track failed at " + this.XY(path[i]) + ": " + AIError.GetLastErrorString());
		this.blocked[path[i]] <- true;
		return false;
	}
	return true;
}

/*
 * One-way path signals every SIGNAL_GAP tiles along a track, for trains running up (along the
 * path) or down. The first and last few tiles are left plain: the stations at both ends have
 * signals of their own.
 */
function RailTestAI::SignalPath(path, up)
{
	local n = 0;
	for (local i = 3; i < path.len() - 3; i++) {
		if (i - 3 < SIGNAL_GAP * (n + 1) - SIGNAL_GAP / 2 || !this.IsSingleTrack(path[i])) continue;
		if (path.len() - 3 - i < SIGNAL_GAP / 2) break;
		if (this.Signal(path[i], up ? path[i - 1] : path[i + 1], AIRail.SIGNALTYPE_PBS_ONEWAY)) n++;
	}
	return n;
}

/* ---------- stations ---------- */

/*
 * A station block, in the line's frame: columns `a` run up the line (direction st.al) and rows `r`
 * run to its left (st.lf), from the block's origin tile st.o.
 */
function RailTestAI::P(st, a, r) { return st.o + this.DirOffset(st.al) * a + this.DirOffset(st.lf) * r; }

/*
 * The columns of a station block of kind 0 (terminus at the start of the line, its buffers at
 * column 0), 1 (through station) or 2 (terminus at the end, buffers at the last column).
 * Terminus columns from the buffers out: depot, platforms, platform starter signals, crossover
 * ladder (2 * (n - 1) columns), entry/exit signals, waypoints.
 */
function RailTestAI::Spec(kind, n)
{
	local L = PLATFORM_LEN;
	if (kind == 1) return { len = L + 2, plat = 1, gates = [0, L + 1], psig = null, ladder = null, wp = null, depot = null };
	if (kind == 2) return { len = 2 * n + L + 2, wp = 0, gates = [1], ladder = 2, inward = 1, psig = 2 * n, plat = 2 * n + 1, depot = 2 * n + L + 1 };
	return { len = 2 * n + L + 2, depot = 0, plat = 1, psig = L + 1, ladder = L + 2 * n - 1, inward = -1, gates = [L + 2 * n], wp = L + 2 * n + 1 };
}

/* The tiles a station block needs. */
function RailTestAI::BlockTiles(st)
{
	local tiles = [];
	for (local a = 0; a < st.spec.len; a++) {
		for (local r = 0; r < st.n; r++) {
			if (a == st.spec.depot && r != 0) continue;
			tiles.append(this.P(st, a, r));
		}
	}
	return tiles;
}

/* The north-most platform tile, where BuildRailStation starts. */
function RailTestAI::StationTop(st)
{
	local best = null;
	foreach (a in [st.spec.plat, st.spec.plat + PLATFORM_LEN - 1]) {
		foreach (r in [0, st.n - 1]) {
			local t = this.P(st, a, r);
			if (best == null || (AIMap.GetTileX(t) <= AIMap.GetTileX(best) && AIMap.GetTileY(t) <= AIMap.GetTileY(best))) best = t;
		}
	}
	return best;
}

/* The tiles just outside the block where the line's tracks start (lo: before column 0, hi: after the last). */
function RailTestAI::Port(st, hi, r) { return hi ? this.P(st, st.spec.len, r) : this.P(st, -1, r); }

/*
 * Find a site for a station block of the given kind in a town, its columns running in direction al.
 * With join set, try to make the platforms part of that station. Returns the station plan or null.
 */
function RailTestAI::FindSite(town, kind, al, n, join)
{
	local st = { town = town, kind = kind, al = al, lf = this.Left(al), n = n, spec = this.Spec(kind, n), o = null, join = join, station = null, depot = null, wps = {} };
	local centre = AITown.GetLocation(town);
	local r = 16;
	local tiles = AITileList();
	tiles.AddRectangle(this.D(max(2, AIMap.GetTileX(centre) - r), max(2, AIMap.GetTileY(centre) - r)),
			this.D(min(AIMap.GetMapSizeX() - 3, AIMap.GetTileX(centre) + r), min(AIMap.GetMapSizeY() - 3, AIMap.GetTileY(centre) + r)));
	tiles.Valuate(AITile.IsBuildable);
	tiles.KeepValue(1);
	tiles.Valuate(AIMap.DistanceManhattan, centre);
	tiles.KeepAboveValue(2);
	tiles.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	local axis = this.IsXDir(al) ? AIRail.RAILTRACK_NE_SW : AIRail.RAILTRACK_NW_SE;
	local tried = 0;
	foreach (c, _ in tiles) {
		/* c is the middle of the platforms. */
		st.o = c - this.DirOffset(al) * (st.spec.plat + PLATFORM_LEN / 2) - this.DirOffset(st.lf) * (n / 2);
		local ok = true;
		foreach (t in this.BlockTiles(st)) {
			if (!this.InMap(t) || (t in this.reserved) || (t in this.blocked) || !AITile.IsBuildable(t)) { ok = false; break; }
		}
		/* Crossovers are curves, which need flat land. */
		if (ok && st.spec.ladder != null) {
			for (local i = 0; i < 2 * n - 2 && ok; i++) {
				for (local row = 0; row < n && ok; row++) ok = AITile.GetSlope(this.P(st, st.spec.ladder + st.spec.inward * i, row)) == AITile.SLOPE_FLAT;
			}
		}
		if (!ok) continue;
		/* Room for the tracks to run straight out of the station far enough to turn either way. */
		for (local row = 0; row < n && ok; row++) {
			for (local i = 0; i <= n && ok; i++) {
				if (kind != 0 && this.StepCost(this.P(st, -1 - i, row), al) == null) ok = false;
				if (kind != 2 && this.StepCost(this.P(st, st.spec.len + i, row), al) == null) ok = false;
			}
		}
		if (!ok) continue;
		if (++tried > 60) break;
		{
			local test = AITestMode();
			if (!AIRail.BuildRailStation(this.StationTop(st), axis, n, PLATFORM_LEN, join == null ? AIStation.STATION_NEW : join)) continue;
			for (local a = 0; a < st.spec.len && ok; a++) {
				if (a >= st.spec.plat && a < st.spec.plat + PLATFORM_LEN) continue;
				if (a == st.spec.depot) {
					ok = AIRail.BuildRailDepot(this.P(st, a, 0), this.P(st, a + (a == 0 ? 1 : -1), 0));
					continue;
				}
				for (local row = 0; row < n && ok; row++) ok = AIRail.BuildRail(this.P(st, a - 1, row), this.P(st, a, row), this.P(st, a + 1, row));
			}
		}
		if (!ok) continue;
		return st;
	}
	return null;
}

/* Reserve (or release) a station block's tiles and its ports for the pathfinder. */
function RailTestAI::Reserve(st, on)
{
	local tiles = this.BlockTiles(st);
	for (local r = 0; r < st.n; r++) {
		if (st.kind != 0) tiles.append(this.Port(st, false, r));
		if (st.kind != 2) tiles.append(this.Port(st, true, r));
	}
	foreach (t in tiles) {
		if (on) this.reserved[t] <- true;
		else if (t in this.reserved) delete this.reserved[t];
	}
}

/* A crossover at column a from row p to row q (next to it), for trains moving in direction s (+1 or -1). */
function RailTestAI::Crossover(st, a, p, q, s)
{
	return this.Rail(this.P(st, a - s, p), this.P(st, a, p), this.P(st, a, q)) &&
			this.Rail(this.P(st, a, p), this.P(st, a, q), this.P(st, a + s, q));
}

/* Build a planned station block: platforms, track, crossovers, signals, waypoints and depot. */
function RailTestAI::BuildBlock(st)
{
	local spec = st.spec, n = st.n;
	local axis = this.IsXDir(st.al) ? AIRail.RAILTRACK_NE_SW : AIRail.RAILTRACK_NW_SE;
	local top = this.StationTop(st);
	local ok = false;
	for (local i = 0; !ok; i++) {
		ok = AIRail.BuildRailStation(top, axis, n, PLATFORM_LEN, st.join == null ? AIStation.STATION_NEW : st.join);
		if (!ok && st.join != null && i == 0) { st.join = null; continue; } // the station it was to join is gone
		if (!ok && !this.Again(i)) { AILog.Warning(AITown.GetName(st.town) + ": station failed: " + AIError.GetLastErrorString()); return false; }
	}
	for (local a = spec.plat; a < spec.plat + PLATFORM_LEN; a++) for (local r = 0; r < n; r++) this.built.append(this.P(st, a, r));
	st.station = AIStation.GetStationID(top);
	if (st.join == null) {
		local name = AITown.GetName(st.town);
		if (!AIStation.SetName(st.station, name + " Central")) AIStation.SetName(st.station, name + " Parkway");
	}
	/* Plain track in every row of every column but the platforms and the depot. */
	for (local a = 0; a < spec.len; a++) {
		if ((a >= spec.plat && a < spec.plat + PLATFORM_LEN) || a == spec.depot) continue;
		for (local r = 0; r < n; r++) if (!this.Rail(this.P(st, a - 1, r), this.P(st, a, r), this.P(st, a + 1, r))) return false;
	}
	local layout = this.Layout(n);
	if (st.kind != 1) {
		/* Ladder: crossovers up the rows, then down, in the direction into the terminus. */
		local s = spec.inward;
		for (local p = 0; p < n - 1; p++) {
			if (!this.Crossover(st, spec.ladder + s * p, p, p + 1, s)) return false;
			if (!this.Crossover(st, spec.ladder + s * (n - 1 + (n - 2 - p)), p + 1, p, s)) return false;
		}
		/* Starter signals at the platform ends, for trains leaving. */
		for (local r = 0; r < n; r++) {
			if (!this.Signal(this.P(st, spec.psig, r), this.P(st, spec.psig + s, r), AIRail.SIGNALTYPE_PBS)) return false;
		}
		/* Waypoints on the tracks out of the terminus, where that direction has more than one track. */
		local out_up = st.kind == 0;
		if (this.SplitDirection(n, out_up)) {
			for (local r = 0; r < n; r++) {
				if (layout[r][0] != out_up) continue;
				local t = this.P(st, spec.wp, r);
				for (local i = 0; !AIRail.BuildRailWaypoint(t); i++) if (!this.Again(i)) return false;
				st.wps[layout[r][1]] <- t;
			}
		}
		/* The depot, behind platform 0. */
		local d = this.P(st, spec.depot, 0), front = this.P(st, spec.depot - s, 0);
		for (local i = 0; !AIRail.BuildRailDepot(d, front); i++) if (!this.Again(i)) return false;
		this.built.append(d);
		st.depot = d;
	}
	/* Entry and exit signals, each facing the way its track runs. */
	foreach (g in spec.gates) {
		for (local r = 0; r < n; r++) {
			local from = this.P(st, layout[r][0] ? g - 1 : g + 1, r);
			if (!this.Signal(this.P(st, g, r), from, AIRail.SIGNALTYPE_PBS_ONEWAY)) return false;
		}
	}
	return true;
}

/* ---------- planning a line ---------- */

/*
 * The best chain of towns for a new line not tried before: two end towns 45 to 150 tiles apart
 * and up to three towns roughly on the way, at least MIN_STOP_GAP apart. With `via` set, the
 * chain must start or end in one of those towns (where an earlier line has a station).
 */
function RailTestAI::PickChain(via)
{
	local towns = AITownList();
	towns.Valuate(AITown.GetPopulation);
	towns.KeepAboveValue(200);
	local list = [];
	foreach (t, pop in towns) list.append({ id = t, pop = pop, loc = AITown.GetLocation(t) });
	local best = null, best_score = 0;
	foreach (a in list) {
		foreach (b in list) {
			if (a.id >= b.id) continue;
			if (via != null && !(a.id in via) && !(b.id in via)) continue;
			local d = AIMap.DistanceManhattan(a.loc, b.loc);
			if (d < 45 || d > 150) continue;
			if ((a.id + "-" + b.id) in this.tried) continue;
			local mids = [];
			foreach (c in list) {
				if (c.id == a.id || c.id == b.id) continue;
				local da = AIMap.DistanceManhattan(a.loc, c.loc), db = AIMap.DistanceManhattan(c.loc, b.loc);
				if (da < MIN_STOP_GAP || db < MIN_STOP_GAP || da + db > d * 6 / 5 + 6) continue;
				mids.append({ id = c.id, pop = c.pop, da = da });
			}
			mids.sort(function(x, y) { return y.pop > x.pop ? 1 : (y.pop < x.pop ? -1 : 0); });
			local chosen = [];
			foreach (c in mids) {
				if (chosen.len() >= 3) break;
				local ok = true;
				foreach (o in chosen) if (AIMap.DistanceManhattan(AITown.GetLocation(o.id), AITown.GetLocation(c.id)) < MIN_STOP_GAP) ok = false;
				if (ok) chosen.append(c);
			}
			if (chosen.len() == 0) continue;
			chosen.sort(function(x, y) { return x.da > y.da ? 1 : (x.da < y.da ? -1 : 0); });
			local score = a.pop + b.pop;
			foreach (c in chosen) score += c.pop;
			score = score * 100 / (100 + d); // shorter lines are cheaper to build
			if (score > best_score) {
				best_score = score;
				best = [a.id];
				foreach (c in chosen) best.append(c.id);
				best.append(b.id);
			}
		}
	}
	return best;
}

/* The number of tracks for a line: the "tracks" setting, or by the towns' size. */
function RailTestAI::TrackCount(chain)
{
	local n = this.GetSetting("tracks");
	if (n >= 2 && n <= 4) return n;
	local pop = 0;
	foreach (t in chain) pop += AITown.GetPopulation(t);
	return pop > 6000 ? 4 : pop > 3000 ? 3 : 2;
}

/* Demolish everything built for a line that could not be finished. */
function RailTestAI::ClearBuilt()
{
	foreach (t in this.built) this.Unbuild(t);
	this.built = [];
}

/* Take up our track (or station, depot) on a tile, leaving the road of a level crossing. */
function RailTestAI::Unbuild(t)
{
	if (AIRail.IsLevelCrossingTile(t)) { AIRail.RemoveRailTrack(t, AIRail.GetRailTracks(t)); return; }
	if (AITile.GetOwner(t) != AICompany.ResolveCompanyID(AICompany.COMPANY_SELF)) return;
	/* Demolishing one tile of a rail station removes all its platforms: those of another line it is
	 * joined to as well. Take up just this tile. */
	if (AIRail.IsRailStationTile(t)) AIRail.RemoveRailStationTileRectangle(t, t, false);
	else if (AIRail.IsRailWaypointTile(t)) AIRail.RemoveRailWaypointTileRectangle(t, t, false);
	else AITile.DemolishTile(t);
}

/* What building the planned stations and tracks would cost, with their signals. */
function RailTestAI::Price(stations, sections)
{
	local acc = AIAccounting();
	local signals = 0;
	{
		local test = AITestMode();
		foreach (st in stations) {
			local axis = this.IsXDir(st.al) ? AIRail.RAILTRACK_NE_SW : AIRail.RAILTRACK_NW_SE;
			AIRail.BuildRailStation(this.StationTop(st), axis, st.n, PLATFORM_LEN, AIStation.STATION_NEW);
			foreach (t in this.BlockTiles(st)) AIRail.BuildRail(t - this.DirOffset(st.al), t, t + this.DirOffset(st.al));
			signals += st.n * 2;
		}
		foreach (paths in sections) {
			foreach (path in paths) {
				for (local i = 1; i < path.len() - 1; i++) {
					if (path[i] in this.bridges) {
						local e = this.bridges[path[i]];
						local j = i + AIMap.DistanceManhattan(path[i], e);
						if (j < path.len() && path[j] == e) {
							AIBridge.BuildBridge(AIVehicle.VT_RAIL, this.BridgeType(j - i + 1), path[i], e);
							i = j;
							continue;
						}
					}
					AIRail.BuildRail(path[i - 1], path[i], path[i + 1]);
				}
				signals += path.len() / SIGNAL_GAP;
			}
		}
	}
	return acc.GetCosts() + signals * AIRail.GetBuildCost(this.rail_type, AIRail.BT_SIGNAL);
}

/* Money we can spend: cash in hand and what can still be borrowed. */
function RailTestAI::Spendable()
{
	return AICompany.GetBankBalance(AICompany.COMPANY_SELF) + AICompany.GetMaxLoanAmount() - AICompany.GetLoanAmount();
}

/* Our rail station in a town, if a line already serves it. */
function RailTestAI::StationIn(town)
{
	foreach (line in this.lines) {
		foreach (i, t in line.towns) if (t == town && AIStation.IsValidStation(line.stations[i])) return line.stations[i];
	}
	return null;
}

/*
 * Plan and build a line with n tracks through the towns of the chain, in order. Returns "ok",
 * "money" (too expensive for now) or "fail" (no room for a station or a track).
 */
function RailTestAI::BuildLine(chain, n)
{
	local k = chain.len();
	local names = [];
	foreach (t in chain) names.append(AITown.GetName(t));
	local route = names[0];
	for (local i = 1; i < k; i++) route += " - " + names[i];
	AILog.Info("Planning a " + n + "-track line: " + route);
	this.reserved = {};
	this.tinfo = {};
	this.built = [];
	this.bridges = {};
	this.bridge_ok = {};

	/* Station sites, each block's columns running from the town before to the town after. */
	local stations = [];
	for (local i = 0; i < k; i++) {
		local kind = i == 0 ? 0 : (i == k - 1 ? 2 : 1);
		local from = AITown.GetLocation(chain[i == 0 ? 0 : i - 1]), to = AITown.GetLocation(chain[i == k - 1 ? k - 1 : i + 1]);
		local al = this.DirTowards(from, to);
		local join = this.StationIn(chain[i]);
		local st = this.FindSite(chain[i], kind, al, n, join);
		if (st == null && join != null) st = this.FindSite(chain[i], kind, al, n, null);
		if (st == null) { AILog.Info(names[i] + ": no room for a " + n + "-track " + (kind == 1 ? "through station" : "terminus")); return "fail"; }
		this.Reserve(st, true);
		stations.append(st);
	}

	/* Paths for every track of every section, right to left. */
	local sections = [];
	for (local i = 0; i < k - 1; i++) {
		local paths = this.PlanSection(stations[i], stations[i + 1]);
		if (paths == null) { AILog.Info(names[i] + " - " + names[i + 1] + ": no route for " + n + " tracks (" + this.pf_nodes + " nodes)"); return "fail"; }
		AILog.Info(names[i] + " - " + names[i + 1] + ": " + paths[0].len() + " tiles");
		sections.append(paths);
	}

	local e = this.Engines();
	if (e == null) { AILog.Warning("No train engines"); return "fail"; }
	local cost = this.Price(stations, sections) + this.TrainPrice(e, LOCAL) + this.TrainPrice(e, EXPRESS);
	local can = this.Spendable();
	AILog.Info("Cost about " + cost + ", can spend " + can);
	if (cost > can * 97 / 100) return "money";

	/* Build: stations first, so the tracks connect to them. */
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
	foreach (st in stations) {
		if (!this.BuildBlock(st)) { AILog.Info(AITown.GetName(st.town) + ": station block failed: " + AIError.GetLastErrorString()); this.ClearBuilt(); return "fail"; }
	}
	local signals = 0;
	for (local i = 0; i < k - 1; i++) {
		local a = stations[i], b = stations[i + 1];
		local paths = sections[i];
		this.mine = {};
		local ok = false;
		for (local attempt = 0; attempt < 6 && !ok; attempt++) {
			if (attempt > 0) {
				/* Take up what was laid and search again around the tile that failed. */
				foreach (t, _ in this.mine) this.Unbuild(t);
				this.mine = {};
				foreach (path in paths) foreach (t in path) if (t in this.reserved) delete this.reserved[t];
				paths = this.PlanSection(a, b);
				if (paths == null) break;
			}
			ok = true;
			for (local r = 0; r < n && ok; r++) ok = this.BuildPath(paths[r], this.P(a, a.spec.len - 1, r), this.P(b, 0, r));
		}
		if (!ok) {
			AILog.Info(names[i] + " - " + names[i + 1] + ": gave up laying track");
			this.ClearBuilt();
			return "fail";
		}
		for (local r = 0; r < n; r++) signals += this.SignalPath(paths[r], this.Layout(n)[r][0]);
	}
	this.reserved = {};
	this.mine = {};

	local line = {
		name = this.Between(names[0], names[k - 1]),
		n = n,
		towns = chain,
		stations = [],
		ptiles = [],
		depot = stations[0].depot,
		orders = {},
		groups = {},
	};
	foreach (st in stations) {
		line.stations.append(st.station);
		line.ptiles.append(this.P(st, st.spec.plat, 0));
	}
	/* Express calls at the largest town between the ends, when there are two or more. */
	local fast = [0];
	if (k > 3) {
		local big = 1;
		for (local i = 2; i < k - 1; i++) if (AITown.GetPopulation(chain[i]) > AITown.GetPopulation(chain[big])) big = i;
		fast.append(big);
	}
	fast.append(k - 1);
	local all = [];
	for (local i = 0; i < k; i++) all.append(i);
	line.orders.L <- this.Orders(line, stations, all, LOCAL);
	line.orders.E <- this.Orders(line, stations, fast, EXPRESS);
	this.lines.append(line);
	this.built = [];

	local trains = { L = n == 4 ? 3 : 2, E = n >= 3 ? 2 : 1 };
	foreach (svc in ["L", "E"]) {
		for (local i = 0; i < trains[svc]; i++) {
			this.BuildTrain(line, svc);
			this.Sleep(74 * 3); // spread the trains out along the line
		}
	}
	local stops = "";
	foreach (i in fast) stops += (stops == "" ? "" : ", ") + names[i];
	local date = AIDate.GetCurrentDate();
	AILog.Info(AIDate.GetYear(date) + "-" + AIDate.GetMonth(date) + "-" + AIDate.GetDayOfMonth(date) + ": line open: " + route + ", " + n + " tracks, " + signals + " signals on the open line; express calls at " + stops);
	foreach (st in stations) if (st.join == null) this.BuildFeeder(st.station);
	return "ok";
}

/*
 * Orders for a service calling at the stations with the given indices, up the line and back,
 * going via the waypoint that keeps it to its own track out of each terminus (if any). Before
 * each terminus a train due for servicing runs on through platform 0 into the depot behind it,
 * and comes out into that platform: the depots can only be reached from trains arriving there,
 * so the game's own servicing would not find them.
 */
function RailTestAI::Orders(line, stations, stops, service)
{
	local orders = [];
	local last = stations.len() - 1;
	local flags = AIOrder.OF_NON_STOP_INTERMEDIATE;
	local service_flags = AIOrder.OF_NON_STOP_INTERMEDIATE | AIOrder.OF_SERVICE_IF_NEEDED;
	foreach (i in stops) {
		if (i == last) orders.append([stations[last].depot, service_flags]);
		orders.append([line.ptiles[i], flags]);
		if (i == 0 && (service in stations[0].wps)) orders.append([stations[0].wps[service], flags]);
	}
	if (service in stations[last].wps) orders.append([stations[last].wps[service], flags]);
	for (local j = stops.len() - 2; j > 0; j--) orders.append([line.ptiles[stops[j]], flags]);
	orders.append([stations[0].depot, service_flags]);
	return orders;
}

/* ---------- trains ---------- */

/*
 * Engines: the fastest locomotive for express trains, and for local trains the cheapest one at
 * least two thirds as fast; the passenger wagon with the most seats.
 */
function RailTestAI::Engines()
{
	local locos = AIEngineList(AIVehicle.VT_RAIL);
	locos.Valuate(AIEngine.IsBuildable); locos.KeepValue(1);
	locos.Valuate(AIEngine.IsWagon); locos.KeepValue(0);
	locos.Valuate(AIEngine.HasPowerOnRail, this.rail_type); locos.KeepValue(1);
	locos.Valuate(AIEngine.GetMaxSpeed);
	locos.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	local wagons = AIEngineList(AIVehicle.VT_RAIL);
	wagons.Valuate(AIEngine.IsBuildable); wagons.KeepValue(1);
	wagons.Valuate(AIEngine.IsWagon); wagons.KeepValue(1);
	wagons.Valuate(AIEngine.CanRunOnRail, this.rail_type); wagons.KeepValue(1);
	wagons.Valuate(AIEngine.GetCargoType); wagons.KeepValue(this.pax);
	wagons.Valuate(AIEngine.GetCapacity);
	wagons.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	if (locos.IsEmpty() || wagons.IsEmpty()) return null;
	local express = locos.Begin();
	local top = AIEngine.GetMaxSpeed(express);
	local slow = express;
	foreach (l, speed in locos) {
		if (speed * 3 < top * 2) continue;
		if (AIEngine.GetPrice(l) < AIEngine.GetPrice(slow)) slow = l;
	}
	return { E = express, L = slow, wagon = wagons.Begin() };
}

/* Wagons per train: express trains fill the platform, local trains are a tile shorter. */
function RailTestAI::Wagons(svc) { return svc == "E" ? 2 * PLATFORM_LEN - 1 : 2 * PLATFORM_LEN - 3; }

function RailTestAI::TrainPrice(e, service)
{
	local svc = service == EXPRESS ? "E" : "L";
	return AIEngine.GetPrice(e[svc]) + this.Wagons(svc) * AIEngine.GetPrice(e.wagon);
}

/* A train for a line's service ("L" or "E"), in the line's group for it, sharing the service's orders. */
function RailTestAI::BuildTrain(line, svc)
{
	local e = this.Engines();
	if (e == null) return null;
	local len = "len" in line ? line.len : PLATFORM_LEN;
	local train = AIVehicle.BuildVehicle(line.depot, e[svc == "E" ? "E" : "L"]);
	if (!AIVehicle.IsValidVehicle(train)) { AILog.Warning("Train failed: " + AIError.GetLastErrorString()); return null; }
	local limit = len * 16;
	local wagons = svc == "O" ? 2 * len - 3 : this.Wagons(svc);
	for (local i = 0; i < wagons; i++) {
		local w = AIVehicle.BuildVehicle(line.depot, e.wagon);
		if (!AIVehicle.IsValidVehicle(w)) break;
		AIVehicle.MoveWagon(w, 0, train, AIVehicle.GetNumWagons(train) - 1);
		if (AIVehicle.GetLength(train) > limit) { AIVehicle.SellWagon(train, AIVehicle.GetNumWagons(train) - 1); break; }
	}
	local share = null;
	if ((svc in line.groups) && AIGroup.IsValidGroup(line.groups[svc])) {
		foreach (v, _ in AIVehicleList_Group(line.groups[svc])) {
			if (AIVehicle.GetState(v) != AIVehicle.VS_CRASHED && AIOrder.GetOrderCount(v) > 0) { share = v; break; }
		}
	}
	if (share != null) {
		AIOrder.ShareOrders(train, share);
	} else {
		foreach (o in line.orders[svc]) AIOrder.AppendOrder(train, o[0], o[1]);
	}
	if ((svc in line.groups) && AIGroup.IsValidGroup(line.groups[svc])) {
		AIGroup.MoveVehicle(line.groups[svc], train);
	} else {
		local g = this.NameLine(train, line.name + (svc == "E" ? " Express" : svc == "L" ? " Local" : ""));
		if (g != null) line.groups[svc] <- g;
	}
	AIVehicle.StartStopVehicle(train);
	return train;
}

/* Trains of a line's service still running. */
function RailTestAI::Running(line, svc)
{
	if (!(svc in line.groups) || !AIGroup.IsValidGroup(line.groups[svc])) return 0;
	local list = AIVehicleList_Group(line.groups[svc]);
	list.Valuate(AIVehicle.GetState); list.RemoveValue(AIVehicle.VS_CRASHED);
	return list.Count();
}

/*
 * Keep every line running: replace trains lost (to accidents at level crossings), and add trains
 * where passengers pile up, up to a train per station for local services and one per track for
 * express ones, and three per track in all.
 */
function RailTestAI::ManageLines()
{
	this.ReportStuck();
	foreach (line in this.lines) {
		local locals = this.Running(line, "L"), expresses = this.Running(line, "E");
		local e = this.Engines();
		if (e == null || this.Spendable() < this.TrainPrice(e, EXPRESS)) continue;
		if (locals < 2) { this.BuildTrain(line, "L"); continue; }
		if (expresses < 1) { this.BuildTrain(line, "E"); continue; }
		local waiting = 0;
		foreach (s in line.stations) if (AIStation.IsValidStation(s)) waiting += AIStation.GetCargoWaiting(s, this.pax);
		waiting /= line.stations.len();
		if (waiting < 150) continue;
		if (locals + expresses >= 3 * line.n) continue; // a terminus has a platform per track: more would queue
		if (AICompany.GetBankBalance(AICompany.COMPANY_SELF) < this.TrainPrice(e, EXPRESS) * 2) continue;
		local svc = (expresses * 2 < locals && expresses < line.n) ? "E" : (locals < line.stations.len() + 1 ? "L" : (expresses < line.n ? "E" : null));
		if (svc == null) continue;
		if (this.BuildTrain(line, svc) != null) AILog.Info(line.name + ": " + waiting + " waiting per station, added a " + (svc == "E" ? "express" : "local") + " train");
	}
}

/* Own lines and open access services: everything with train groups. */
function RailTestAI::AllServices()
{
	local all = [];
	foreach (line in this.lines) all.append(line);
	foreach (oa in this.open) all.append(oa);
	return all;
}

/*
 * Log trains standing at the same tile outside a station at two checks in a row (a month
 * apart): stuck at a signal, or lost. A test of the signalling, and of tools that should spot it.
 */
function RailTestAI::ReportStuck()
{
	local now = {};
	foreach (line in this.AllServices()) {
		foreach (svc, g in line.groups) {
			if (!AIGroup.IsValidGroup(g)) continue;
			foreach (v, _ in AIVehicleList_Group(g)) {
				if (AIVehicle.GetState(v) != AIVehicle.VS_RUNNING || AIVehicle.GetCurrentSpeed(v) > 0) continue;
				local t = AIVehicle.GetLocation(v);
				if (AITile.IsStationTile(t)) continue;
				now[v] <- t;
				if ((v in this.stopped) && this.stopped[v] == t) {
					AILog.Warning(AIVehicle.GetName(v) + " stuck at " + this.XY(t) + ", heading for order " + AIOrder.ResolveOrderPosition(v, AIOrder.ORDER_CURRENT));
				}
			}
		}
	}
	this.stopped = now;
}

/* ---------- open access: trains on other companies' lines ---------- */

/* Whether rail infrastructure sharing is on, so trains may run on other companies' track. */
function RailTestAI::RailSharing()
{
	local s = "economy.infrastructure_sharing[0]";
	return AIGameSettings.IsValid(s) && AIGameSettings.GetValue(s) != 0;
}

/* Every rail depot of another company: depot -> owner. The map is scanned in strips. */
function RailTestAI::ForeignDepots()
{
	local me = AICompany.ResolveCompanyID(AICompany.COMPANY_SELF);
	local found = {};
	local mx = AIMap.GetMapSizeX() - 2, my = AIMap.GetMapSizeY() - 2;
	for (local y = 1; y <= my; y += 16) {
		local list = AITileList();
		list.AddRectangle(this.D(1, y), this.D(mx, min(y + 15, my)));
		list.Valuate(AIRail.IsRailDepotTile); list.KeepValue(1);
		list.Valuate(AITile.GetOwner);
		foreach (t, o in list) if (o != me && AICompany.ResolveCompanyID(o) != AICompany.COMPANY_INVALID) found[t] <- o;
	}
	return found;
}

/*
 * The tiles a rail tile connects to, whatever its owner: along its track pieces (a plain tile, a
 * station, waypoint or level crossing), to the far head of a bridge, or out of a depot's front.
 * Track bits per edge: NE 1|4|32, SW 1|8|16, NW 2|4|16, SE 2|8|32.
 */
function RailTestAI::RailNeighbours(t)
{
	if (AIRail.IsRailDepotTile(t)) return [AIRail.GetRailDepotFrontTile(t)];
	if (AIBridge.IsBridgeTile(t)) {
		if (!AITile.HasTransportType(t, AITile.TRANSPORT_RAIL)) return [];
		local o = AIBridge.GetOtherBridgeEnd(t);
		local d = this.DirTowards(t, o);
		return [t - this.DirOffset(d), o];
	}
	local bits = AIRail.GetRailTracks(t);
	if (bits == AIRail.RAILTRACK_INVALID) return [];
	local out = [];
	/* Edge masks in DirOffset order: +x (SW), -x (NE), +y (SE), -y (NW). */
	foreach (d, mask in [25, 37, 42, 22]) {
		if ((bits & mask) == 0) continue;
		local u = t + this.DirOffset(d);
		local back = [37, 25, 22, 42][d];
		if (AIRail.IsRailDepotTile(u)) { if (AIRail.GetRailDepotFrontTile(u) == t) out.append(u); continue; }
		if (AIBridge.IsBridgeTile(u)) {
			if (AITile.HasTransportType(u, AITile.TRANSPORT_RAIL) && this.DirTowards(u, AIBridge.GetOtherBridgeEnd(u)) == d) out.append(u);
			continue;
		}
		local ub = AIRail.GetRailTracks(u);
		if (ub != AIRail.RAILTRACK_INVALID && (ub & back) != 0) out.append(u);
	}
	return out;
}

/*
 * Follow another company's line from one of its depots, over its own track only: its stations in
 * the order a train meets them leaving the depot (nearest tile of each), and its depots with their
 * distance. Returns { owner, depot, stops = [tile...], depots = { depot -> distance } }, or null.
 */
function RailTestAI::FollowLine(depot)
{
	local owner = AITile.GetOwner(depot);
	local depth = {};
	depth[depot] <- 0;
	local queue = [depot], depots = {}, stations = {};
	for (local head = 0; head < queue.len() && queue.len() < 30000; head++) {
		local t = queue[head];
		foreach (u in this.RailNeighbours(t)) {
			if ((u in depth) || AITile.GetOwner(u) != owner) continue;
			depth[u] <- depth[t] + 1;
			queue.append(u);
			if (AIRail.IsRailDepotTile(u)) depots[u] <- depth[u];
			if (AIRail.IsRailStationTile(u)) {
				local s = AIStation.GetStationID(u);
				if (!(s in stations)) stations[s] <- u;
			}
		}
	}
	if (stations.len() < 2) return null;
	local order = AIList();
	foreach (s, u in stations) order.AddItem(u, depth[u]);
	order.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	local stops = [];
	foreach (u, _ in order) stops.append(u);
	depots[depot] <- 0;
	return { owner = owner, depot = depot, stops = stops, depots = depots };
}

/* Platform length, in tiles, of the station tile t, along the axis of a train entering from `from`. */
function RailTestAI::PlatformLength(t, from)
{
	local s = AIStation.GetStationID(t), step = t - from, len = 0;
	for (local u = t; AIRail.IsRailStationTile(u) && AIStation.GetStationID(u) == s; u += step) len++;
	return len;
}

/*
 * Start an open access service on another company's line: trains of ours, bought in its depot,
 * calling at all its stations and serviced at its depots, paying it the rail sharing fee for every
 * day on its track. One line per company it can reach, the one with the most stations not served yet.
 */
function RailTestAI::TryOpenAccess()
{
	local served = {};
	foreach (oa in this.open) foreach (u in oa.stops) served[AIStation.GetStationID(u)] <- true;
	local best = null;
	foreach (depot, owner in this.ForeignDepots()) {
		if (AIRail.GetRailType(depot) != this.rail_type) continue;
		local line = this.FollowLine(depot);
		if (line == null) continue;
		local known = false;
		foreach (u in line.stops) if (AIStation.GetStationID(u) in served) known = true;
		if (known) continue;
		if (best == null || line.stops.len() > best.stops.len()) best = line;
	}
	if (best == null) return false;
	local first = best.stops[0], last = best.stops[best.stops.len() - 1];
	local far = null;
	foreach (d, dist in best.depots) {
		if (far == null || AIMap.DistanceManhattan(AIRail.GetRailDepotFrontTile(d), last) < AIMap.DistanceManhattan(AIRail.GetRailDepotFrontTile(far), last)) far = d;
	}
	local flags = AIOrder.OF_NON_STOP_INTERMEDIATE;
	local service = AIOrder.OF_NON_STOP_INTERMEDIATE | AIOrder.OF_SERVICE_IF_NEEDED;
	local orders = [];
	foreach (i, u in best.stops) {
		if (i == best.stops.len() - 1 && far != best.depot) orders.append([far, service]);
		orders.append([u, flags]);
	}
	for (local i = best.stops.len() - 2; i > 0; i--) orders.append([best.stops[i], flags]);
	orders.append([best.depot, service]);
	local front = AIRail.GetRailDepotFrontTile(best.depot);
	local len = AIRail.IsRailStationTile(front) ? this.PlatformLength(front, best.depot) : PLATFORM_LEN;
	local a = AITown.GetName(AITile.GetClosestTown(first)), b = AITown.GetName(AITile.GetClosestTown(last));
	local oa = {
		owner = best.owner, depot = best.depot, stops = best.stops, len = max(2, len),
		name = this.Between(a, b) + " Open Access", groups = {}, orders = { O = orders }
	};
	local train = this.BuildTrain(oa, "O");
	if (train == null) {
		AILog.Warning("Open access on " + AICompany.GetName(best.owner) + "'s " + this.Between(a, b) + " line failed");
		return false;
	}
	this.open.append(oa);
	AILog.Info(AIDate.GetYear(AIDate.GetCurrentDate()) + "-" + AIDate.GetMonth(AIDate.GetCurrentDate()) + "-" + AIDate.GetDayOfMonth(AIDate.GetCurrentDate()) +
		": open access service on " + AICompany.GetName(best.owner) + "'s line, " + best.stops.len() + " stations: " + oa.name);
	return true;
}

/* Keep each open access service running, with up to OPEN_TRAINS trains, while its line is there. */
function RailTestAI::ManageOpenAccess()
{
	for (local i = this.open.len() - 1; i >= 0; i--) {
		local oa = this.open[i];
		if (!AIRail.IsRailDepotTile(oa.depot) || AITile.GetOwner(oa.depot) != oa.owner || !this.RailSharing()) {
			AILog.Info(oa.name + ": the line or sharing has gone; service ended");
			if ("O" in oa.groups && AIGroup.IsValidGroup(oa.groups.O)) {
				foreach (v, _ in AIVehicleList_Group(oa.groups.O)) { AIVehicle.SendVehicleToDepot(v); this.selling[v] <- true; }
			}
			this.open.remove(i);
			continue;
		}
		local e = this.Engines();
		if (e == null || this.Spendable() < this.TrainPrice(e, LOCAL)) continue;
		/* One train; more only while every train over a year old made money last year. */
		local running = this.Running(oa, "O");
		if (running == 0) { this.BuildTrain(oa, "O"); continue; }
		if (running >= OPEN_TRAINS) continue;
		local paying = true;
		foreach (v, _ in AIVehicleList_Group(oa.groups.O)) {
			if (AIVehicle.GetAge(v) < 365 || AIVehicle.GetProfitLastYear(v) <= 0) paying = false;
		}
		if (paying && this.BuildTrain(oa, "O") != null) AILog.Info(oa.name + ": paying its way, added a train");
	}
	local gone = [];
	foreach (v, _ in this.selling) {
		if (!AIVehicle.IsValidVehicle(v) || (AIVehicle.IsStoppedInDepot(v) && AIVehicle.SellVehicle(v))) gone.append(v);
	}
	foreach (v in gone) delete this.selling[v];
}

/* Borrow only what is needed: repay the loan down to a cash reserve. */
function RailTestAI::ManageMoney()
{
	local cash = AICompany.GetBankBalance(AICompany.COMPANY_SELF);
	local loan = AICompany.GetLoanAmount();
	if (cash < 20000 && loan < AICompany.GetMaxLoanAmount()) AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
	else if (cash > 150000 && loan > 0) AICompany.SetMinimumLoanAmount(max(0, loan - (cash - 100000)));
}

/* A new line: through the towns of an earlier line where possible, so passengers can change. */
function RailTestAI::TryNewLine()
{
	local via = null;
	if (this.lines.len() > 0) {
		if (this.Spendable() < 250000) return;
		via = {};
		foreach (line in this.lines) foreach (t in line.towns) via[t] <- true;
	}
	local chain = this.PickChain(via);
	if (chain == null && via != null) chain = this.PickChain(null);
	if (chain == null) {
		AILog.Info("No more towns to link; looking again in a year");
		this.tried = {};
		this.next_line = AIDate.GetCurrentDate() + 365;
		return;
	}
	this.tried[chain[0] + "-" + chain[chain.len() - 1]] <- true;
	local fixed = this.GetSetting("tracks") >= 2;
	local n = this.TrackCount(chain);
	while (true) {
		local res = this.BuildLine(chain, n);
		if (res == "ok") return;
		if (res == "fail" && !fixed && n > 2) { n--; continue; }
		if (res != "money") return;
		if (!fixed && n > 2) n--;
		else if (chain.len() > 3) chain.remove(chain.len() - 2);
		else return;
	}
}

/* ---------- saving ---------- */

function RailTestAI::Save()
{
	return { lines = this.lines, feeders = this.feeders, tried = this.tried, open = this.open };
}

function RailTestAI::Load(version, data)
{
	if (version < 2) return;
	if ("lines" in data) this.lines = data.lines;
	if ("feeders" in data) this.feeders = data.feeders;
	if ("tried" in data) this.tried = data.tried;
	if ("open" in data) this.open = data.open;
}

/* ---------- feeder buses ---------- */

function RailTestAI::PickBus()
{
	local list = AIEngineList(AIVehicle.VT_ROAD);
	list.Valuate(AIEngine.IsBuildable); list.KeepValue(1);
	list.Valuate(AIEngine.HasPowerOnRoad, this.road_type); list.KeepValue(1);
	list.Valuate(AIEngine.GetCargoType); list.KeepValue(this.pax);
	list.Valuate(AIEngine.GetCapacity);
	list.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	return list.IsEmpty() ? null : list.Begin();
}

function RailTestAI::RoadTilesNear(centre, r)
{
	local tiles = AITileList();
	tiles.AddRectangle(this.D(max(2, AIMap.GetTileX(centre) - r), max(2, AIMap.GetTileY(centre) - r)),
			this.D(min(AIMap.GetMapSizeX() - 3, AIMap.GetTileX(centre) + r), min(AIMap.GetMapSizeY() - 3, AIMap.GetTileY(centre) + r)));
	tiles.Valuate(AIRoad.IsRoadTile); tiles.KeepValue(1);
	tiles.Valuate(AIRail.IsLevelCrossingTile); tiles.KeepValue(0);
	tiles.Valuate(AIMap.DistanceManhattan, centre);
	tiles.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	return tiles;
}

function RailTestAI::BuildBusDepotNear(stop)
{
	local offsets = [this.D(1, 0), this.D(-1, 0), this.D(0, 1), this.D(0, -1)];
	foreach (road, _ in this.RoadTilesNear(stop, 6)) {
		foreach (o in offsets) {
			local t = road + o;
			if (!AITile.IsBuildable(t) || AITile.GetSlope(t) != AITile.SLOPE_FLAT) continue;
			if (!AIRoad.BuildRoadDepot(t, road)) continue;
			if (AIRoad.BuildRoad(t, road)) return t;
			AITile.DemolishTile(t);
		}
	}
	return null;
}

/* A bus stop joined to the rail station (distant join) and one near the town centre, with two buses. */
function RailTestAI::BuildFeeder(station)
{
	local bus = this.PickBus();
	if (bus == null) return;
	local town = AITile.GetClosestTown(AIStation.GetLocation(station));
	local a = null;
	foreach (t, _ in this.RoadTilesNear(AIStation.GetLocation(station), 7)) {
		local axis = this.RoadAxis(t);
		if (axis == null) continue;
		if (AIRoad.BuildDriveThroughRoadStation(t, t + this.DirOffset(axis), AIRoad.ROADVEHTYPE_BUS, station)) { a = t; break; }
	}
	if (a == null) { AILog.Info(AITown.GetName(town) + ": no feeder stop at the station"); return; }
	local b = null;
	foreach (t, _ in this.RoadTilesNear(AITown.GetLocation(town), 6)) {
		if (AIMap.DistanceManhattan(t, a) < 6) continue;
		if (AITile.GetCargoAcceptance(t, this.pax, 1, 1, 3) < 8) continue;
		local axis = this.RoadAxis(t);
		if (axis == null) continue;
		if (AIRoad.BuildDriveThroughRoadStation(t, t + this.DirOffset(axis), AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW)) { b = t; break; }
	}
	if (b == null) { AILog.Info(AITown.GetName(town) + ": no town centre stop"); AIRoad.RemoveRoadStation(a); return; }
	local depot = this.BuildBusDepotNear(a);
	if (depot == null) depot = this.BuildBusDepotNear(b);
	if (depot == null) { AILog.Info(AITown.GetName(town) + ": no bus depot"); return; }
	local f = { station = station, a = a, b = b, depot = depot, vehicles = [] };
	for (local i = 0; i < 2; i++) {
		local v = AIVehicle.BuildVehicle(depot, bus);
		if (!AIVehicle.IsValidVehicle(v)) break;
		if (f.vehicles.len() == 0) {
			AIOrder.AppendOrder(v, a, AIOrder.OF_NON_STOP_INTERMEDIATE);
			AIOrder.AppendOrder(v, b, AIOrder.OF_NON_STOP_INTERMEDIATE);
		} else {
			AIOrder.ShareOrders(v, f.vehicles[0]);
		}
		AIVehicle.StartStopVehicle(v);
		f.vehicles.append(v);
	}
	this.feeders.append(f);
	if (f.vehicles.len() > 0) this.NameLine(f.vehicles[0], this.FeederName(town));
	AILog.Info(AITown.GetName(town) + ": feeder bus line with " + f.vehicles.len() + " buses");
}

/*
 * Replace feeder buses lost to accidents (level crossings), keeping two per feeder line.
 * Buses are counted by the town-centre stop they serve, not by vehicle id: automatic
 * renewal replaces vehicles with new ids.
 */
function RailTestAI::KeepFeeders()
{
	local bus = this.PickBus();
	if (bus == null) return;
	foreach (f in this.feeders) {
		local list = AIVehicleList_Station(AIStation.GetStationID(f.b));
		list.Valuate(AIVehicle.GetVehicleType); list.KeepValue(AIVehicle.VT_ROAD);
		list.Valuate(AIVehicle.GetState); list.RemoveValue(AIVehicle.VS_CRASHED);
		local n = list.Count();
		local share = list.IsEmpty() ? null : list.Begin();
		while (n < 2) {
			local v = AIVehicle.BuildVehicle(f.depot, bus);
			if (!AIVehicle.IsValidVehicle(v)) break;
			if (share == null) {
				AIOrder.AppendOrder(v, f.a, AIOrder.OF_NON_STOP_INTERMEDIATE);
				AIOrder.AppendOrder(v, f.b, AIOrder.OF_NON_STOP_INTERMEDIATE);
				this.NameLine(v, this.FeederName(AITile.GetClosestTown(f.a)));
				share = v;
			} else {
				AIOrder.ShareOrders(v, share);
			}
			AIVehicle.StartStopVehicle(v);
			n++;
		}
	}
}

/* ---------- line names ---------- */

/* A town or industry name cut to at most n bytes, ending in "." when cut, never inside a UTF-8 character. */
function RailTestAI::Short(s, n)
{
	if (s.len() <= n) return s;
	local cut = n - 1;
	while (cut > 0 && (s[cut] & 0xC0) == 0x80) cut--;
	return s.slice(0, cut) + ".";
}

/* "A-B" for two places, or just "A" when both are the same; each name kept short enough for a line name. */
function RailTestAI::Between(a, b)
{
	return a == b ? this.Short(a, 24) : this.Short(a, 16) + "-" + this.Short(b, 16);
}

/*
 * Put a line's vehicle in a new group named after the line, so the game's group list and the MQTT
 * dashboard show the line by name instead of by its stops. Names are kept unique within the company:
 * a second "Foo Circular" becomes "Foo Circular 2". Vehicles added to the line later join the group
 * in KeepLinesGrouped.
 */
function RailTestAI::NameLine(vehicle, name)
{
	local g = AIGroup.CreateGroup(AIVehicle.GetVehicleType(vehicle), AIGroup.GROUP_INVALID);
	if (!AIGroup.IsValidGroup(g)) return null;
	local taken = {};
	foreach (o, _ in AIGroupList()) {
		local n = AIGroup.GetName(o);
		if (o != g && n != null) taken[n] <- true;
	}
	local unique = name;
	for (local i = 2; unique in taken; i++) unique = name + " " + i;
	AIGroup.SetName(g, unique);
	AIGroup.MoveVehicle(g, vehicle);
	AILog.Info("Line named: " + unique);
	return g;
}

/*
 * Keep every line's vehicles in its group: a vehicle outside any group joins the group of a vehicle it
 * shares orders with. A line with no group at all (built before lines were named, or by an older
 * version of this AI) gets one, named from its stops by GuessLineName.
 */
function RailTestAI::KeepLinesGrouped()
{
	foreach (v, _ in AIVehicleList()) {
		if (AIVehicle.GetGroupID(v) != AIGroup.GROUP_DEFAULT || AIOrder.GetOrderCount(v) == 0) continue;
		local g = null;
		foreach (u, _ in AIVehicleList_SharedOrders(v)) {
			if (AIVehicle.GetGroupID(u) != AIGroup.GROUP_DEFAULT) { g = AIVehicle.GetGroupID(u); break; }
		}
		if (g != null) AIGroup.MoveVehicle(g, v);
		else this.NameLine(v, this.GuessLineName(v));
	}
}

/*
 * A line name from a vehicle's orders: the towns its first and last stops are in, and what it carries.
 * A bus line within one town is a "Shuttle" between two stops or a "Circular" through more.
 */
function RailTestAI::GuessLineName(v)
{
	local towns = [], stops = 0;
	for (local i = 0; i < AIOrder.GetOrderCount(v); i++) {
		if (!AIOrder.IsGotoStationOrder(v, i)) continue;
		stops++;
		local t = AITown.GetName(AITile.GetClosestTown(AIOrder.GetOrderDestination(v, i)));
		if (towns.len() == 0 || towns[towns.len() - 1] != t) towns.append(t);
	}
	local where = towns.len() == 0 ? "Depot" : this.Between(towns[0], towns[towns.len() - 1]);
	if (AIVehicle.GetVehicleType(v) == AIVehicle.VT_RAIL) return where + " Line";
	foreach (c, _ in AICargoList()) {
		if (AIVehicle.GetCapacity(v, c) <= 0) continue;
		if (AICargo.HasCargoClass(c, AICargo.CC_PASSENGERS)) return where + (towns.len() > 1 ? " Bus" : stops > 2 ? " Circular" : " Shuttle");
		return AICargo.GetName(c) + " " + where;
	}
	return where + " Line";
}

/* The bus line linking a town's railway station to its centre. */
function RailTestAI::FeederName(town) { return this.Short(AITown.GetName(town), 20) + " Station Link"; }

/* ---------- main ---------- */

function RailTestAI::MakeOrdersNonStop()
{
	local changed = 0;
	foreach (v, _ in AIVehicleList()) {
		for (local i = 0; i < AIOrder.GetOrderCount(v); i++) {
			if (!AIOrder.IsGotoStationOrder(v, i)) continue;
			local flags = AIOrder.GetOrderFlags(v, i);
			if ((flags & AIOrder.OF_NON_STOP_INTERMEDIATE) != 0) continue;
			if (AIOrder.SetOrderFlags(v, i, flags | AIOrder.OF_NON_STOP_INTERMEDIATE)) changed++;
		}
	}
	if (changed > 0) AILog.Info("Made " + changed + " orders non-stop");
}

function RailTestAI::Start()
{
	if (AICompany.GetName(AICompany.COMPANY_SELF).find("RailTest") == null) {
		local i = 1;
		while (!AICompany.SetName("RailTest #" + i)) i++;
	}
	foreach (rt, _ in AIRailTypeList()) { this.rail_type = rt; break; }
	AIRail.SetCurrentRailType(this.rail_type);
	foreach (rt, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_ROAD)) { this.road_type = rt; break; }
	AIRoad.SetCurrentRoadType(this.road_type);
	foreach (c, _ in AICargoList()) {
		if (AICargo.HasCargoClass(c, AICargo.CC_PASSENGERS)) { this.pax = c; break; }
	}
	this.MakeOrdersNonStop();
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
	AILog.Info("Tracks per line: " + (this.GetSetting("tracks") >= 2 ? this.GetSetting("tracks") : "by town size"));

	while (true) {
		local now = AIDate.GetCurrentDate();
		try {
			if (this.lines.len() < MAX_LINES && now >= this.next_line) {
				this.TryNewLine();
				if (this.next_line <= now) this.next_line = now + 30;
			}
			if (this.lines.len() > 0 && this.open.len() < MAX_OPEN && now >= this.next_open) {
				this.next_open = now + 365;
				if (this.RailSharing()) this.TryOpenAccess();
			}
			if (now >= this.next_manage) {
				this.ManageLines();
				this.ManageOpenAccess();
				this.next_manage = now + 30;
			}
			this.KeepFeeders();
			this.KeepLinesGrouped();
			this.ManageMoney();
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(74);
	}
}
