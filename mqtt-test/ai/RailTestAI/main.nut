/*
 * RailTestAI: a small rail AI used to generate cargodist transfers for MQTT testing.
 *
 * The largest town becomes a hub. Up to MAX_SPOKES other towns get a single-track passenger
 * line to it (one train each, terminus stations at both ends). All hub platforms are joined
 * into one station, so passengers can change trains there. Every rail station also gets a
 * feeder bus line to its town centre, with the bus stop joined to the rail station, so cargo
 * travels town centre -> bus -> train -> hub -> train/bus.
 *
 * Track is laid along a path from a simple A* search over tiles (orthogonal steps, no
 * bridges or tunnels, level crossings over straight roads). When a tile cannot be built,
 * it is blocked and the path searched again.
 */

const MAX_SPOKES = 3;
const PLATFORM_LEN = 3;
const WAGONS = 3;

class RailTestAI extends AIController {
	rail_type = null;
	road_type = null;
	pax = null;
	hub = null;          // town id
	hub_station = null;  // station id of the joined hub station
	lines = null;        // [{ town, hub_end, spoke_end, depot, train }]
	tried = null;        // towns tried as spokes
	feeders = null;      // [{ station, a, b, depot, vehicles }]
	blocked = null;      // tiles the pathfinder must avoid (failed builds)
	building = null;     // track tiles laid for the line being built, reusable by its retries

	constructor() {
		this.lines = [];
		this.tried = {};
		this.feeders = [];
		this.blocked = {};
		this.building = {};
	}
}

/* ---------- helpers ---------- */

function RailTestAI::Abs(v) { return v < 0 ? -v : v; }
function RailTestAI::D(dx, dy) { return AIMap.GetTileIndex(dx, dy); }
/* Offsets of the four orthogonal directions: 0 = +x, 1 = -x, 2 = +y, 3 = -y. */
function RailTestAI::DirOffset(d) { return [this.D(1, 0), this.D(-1, 0), this.D(0, 1), this.D(0, -1)][d]; }
function RailTestAI::Opposite(d) { return [1, 0, 3, 2][d]; }
function RailTestAI::IsXDir(d) { return d < 2; }
function RailTestAI::InMap(t) {
	local x = AIMap.GetTileX(t), y = AIMap.GetTileY(t);
	return x > 1 && y > 1 && x < AIMap.GetMapSizeX() - 2 && y < AIMap.GetMapSizeY() - 2;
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

/* Cost of entering tile t moving in direction d, or null if impassable. Sets crossing info via return. */
function RailTestAI::StepCost(t, d)
{
	if (!this.InMap(t) || (t in this.blocked)) return null;
	if (t in this.building) return 1; // our own track from an earlier attempt at this line
	local slope = AITile.GetSlope(t);
	if (AITile.IsSteepSlope(slope)) return null;
	if (AIRoad.IsRoadTile(t)) {
		/* Level crossing: only over a straight road, crossing it at a right angle, on flat ground. */
		if (AIRoad.IsRoadStationTile(t) || AIRoad.IsRoadDepotTile(t) || AIRail.IsRailTile(t)) return null;
		local axis = this.RoadAxis(t);
		if (axis == null || this.IsXDir(axis) == this.IsXDir(d) || slope != AITile.SLOPE_FLAT) return null;
		return 6;
	}
	if (!AITile.IsBuildable(t)) return null;
	if (slope == AITile.SLOPE_FLAT) return 1;
	local along = this.IsXDir(d) ? (slope == AITile.SLOPE_NE || slope == AITile.SLOPE_SW) : (slope == AITile.SLOPE_NW || slope == AITile.SLOPE_SE);
	return along ? 2 : 4;
}

/*
 * A* from `start` (entered moving in direction start_dir) to `goal`. Returns the list of tiles
 * from start to goal, or null. State = tile, direction moved into it, previous direction:
 * reversing within two steps (a 90 degree kink) is not allowed.
 */
function RailTestAI::FindPath(start, start_dir, goal, max_nodes)
{
	local queue = AIPriorityQueue();
	local best = {};
	local came_from = {};
	local key = function(t, d, pd) { return t * 16 + d * 4 + pd; };
	local k0 = key(start, start_dir, start_dir);
	best[k0] <- 0;
	came_from[k0] <- null;
	queue.Insert(k0, AIMap.DistanceManhattan(start, goal));
	local nodes = 0;
	while (!queue.IsEmpty() && nodes < max_nodes) {
		local k = queue.Pop();
		local t = k / 16, d = (k / 4) % 4, pd = k % 4;
		nodes++;
		if (t == goal) {
			local path = [];
			for (local c = k; c != null; c = came_from[c]) path.insert(0, c / 16);
			return path;
		}
		local g = best[k];
		local on_crossing = AIRoad.IsRoadTile(t);
		for (local nd = 0; nd < 4; nd++) {
			if (nd == this.Opposite(d)) continue;          // no reversing
			if (nd == this.Opposite(pd) && nd != d) continue; // no 90 degree kink
			if (on_crossing && nd != d) continue;           // no turning on a level crossing
			local nt = t + this.DirOffset(nd);
			local c = (nt == goal) ? 1 : this.StepCost(nt, nd);
			if (c == null) continue;
			if (nd != d) c += 3;
			local nk = key(nt, nd, d);
			local ng = g + c;
			if ((nk in best) && best[nk] <= ng) continue;
			best[nk] <- ng;
			came_from[nk] <- k;
			queue.Insert(nk, ng + AIMap.DistanceManhattan(nt, goal));
		}
	}
	return null;
}

/*
 * Find a terminus site in a town: PLATFORM_LEN tiles along the axis towards `towards`, with the
 * exit tile (just past the platform, on the side facing `towards`) buildable. With join set, the
 * site must be within the station spread of that station. Returns { tile, dir, platform_end, exit, exit_dir }.
 */
function RailTestAI::FindStationSite(town, towards, join)
{
	local centre = AITown.GetLocation(town);
	local dx = AIMap.GetTileX(towards) - AIMap.GetTileX(centre), dy = AIMap.GetTileY(towards) - AIMap.GetTileY(centre);
	local exit_dir = this.Abs(dx) >= this.Abs(dy) ? (dx >= 0 ? 0 : 1) : (dy >= 0 ? 2 : 3);
	local r = 12;
	local tiles = AITileList();
	tiles.AddRectangle(this.D(max(2, AIMap.GetTileX(centre) - r), max(2, AIMap.GetTileY(centre) - r)),
			this.D(min(AIMap.GetMapSizeX() - 3, AIMap.GetTileX(centre) + r), min(AIMap.GetMapSizeY() - 3, AIMap.GetTileY(centre) + r)));
	tiles.Valuate(AITile.IsBuildable);
	tiles.KeepValue(1);
	tiles.Valuate(AIMap.DistanceManhattan, centre);
	tiles.KeepAboveValue(2); // not on the town centre itself
	tiles.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	local step = this.DirOffset(exit_dir);
	local rail_dir = this.IsXDir(exit_dir) ? AIRail.RAILTRACK_NE_SW : AIRail.RAILTRACK_NW_SE;
	foreach (t, _ in tiles) {
		/* t is the dead-end tile; the platform runs from t towards the exit. */
		local platform_end = t + step * (PLATFORM_LEN - 1);
		local exit = platform_end + step;
		if (!this.InMap(exit) || this.StepCost(exit, exit_dir) == null || AIRoad.IsRoadTile(exit)) continue;
		local top = (exit_dir == 0 || exit_dir == 2) ? t : platform_end; // north-most tile
		if (join != null) {
			local hub_tile = AIStation.GetLocation(join);
			if (AIMap.DistanceMax(top, hub_tile) > 9 || AIMap.DistanceMax(platform_end, hub_tile) > 9) continue;
		}
		{
			local test = AITestMode();
			if (!AIRail.BuildRailStation(top, rail_dir, 1, PLATFORM_LEN, join == null ? AIStation.STATION_NEW : join)) continue;
		}
		return { tile = top, rail_dir = rail_dir, platform_end = platform_end, exit = exit, exit_dir = exit_dir };
	}
	return null;
}

function RailTestAI::BuildStation(site, join)
{
	if (!AIRail.BuildRailStation(site.tile, site.rail_dir, 1, PLATFORM_LEN, join == null ? AIStation.STATION_NEW : join)) {
		AILog.Warning("Station failed: " + AIError.GetLastErrorString());
		return null;
	}
	return AIStation.GetStationID(site.tile);
}

/* Lay track along the path; returns true, or blocks the failing tile and returns false. */
function RailTestAI::BuildPath(path, from_end, to_end)
{
	for (local i = 0; i < path.len(); i++) {
		local prev = i == 0 ? from_end : path[i - 1];
		local next = i == path.len() - 1 ? to_end : path[i + 1];
		if (AIRail.AreTilesConnected(prev, path[i], next)) { this.building[path[i]] <- true; continue; }
		if (AIRail.BuildRail(prev, path[i], next)) { this.building[path[i]] <- true; continue; }
		{
			local err = AIError.GetLastError();
			if (err == AIError.ERR_NOT_ENOUGH_CASH) { this.Sleep(74 * 5); i--; continue; }
			if (err == AIError.ERR_VEHICLE_IN_THE_WAY) { this.Sleep(10); i--; continue; }
			AILog.Info("Track failed at " + AIMap.GetTileX(path[i]) + "," + AIMap.GetTileY(path[i]) + ": " + AIError.GetLastErrorString());
			this.blocked[path[i]] <- true;
			return false;
		}
	}
	return true;
}

/* A depot beside a straight stretch of the path near its start, connected both ways. */
function RailTestAI::BuildDepot(path)
{
	for (local i = 2; i < min(path.len() - 2, 14); i++) {
		local a = path[i - 1], t = path[i], b = path[i + 1];
		local along_x = AIMap.GetTileY(a) == AIMap.GetTileY(b);
		if (!(along_x || AIMap.GetTileX(a) == AIMap.GetTileX(b))) continue; // not straight
		if (AIRoad.IsRoadTile(t)) continue;
		local sides = along_x ? [this.D(0, 1), this.D(0, -1)] : [this.D(1, 0), this.D(-1, 0)];
		foreach (s in sides) {
			local d = t + s;
			if (!AITile.IsBuildable(d) || AITile.GetSlope(d) != AITile.SLOPE_FLAT) continue;
			if (!AIRail.BuildRailDepot(d, t)) continue;
			if (AIRail.BuildRail(d, t, a) && AIRail.BuildRail(d, t, b)) return d;
			AITile.DemolishTile(d);
		}
	}
	return null;
}

function RailTestAI::PickTrain()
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
	return { loco = locos.Begin(), wagon = wagons.Begin() };
}

function RailTestAI::BuildTrain(depot, from_station, to_station)
{
	local kind = this.PickTrain();
	if (kind == null) { AILog.Warning("No train engines"); return null; }
	local train = AIVehicle.BuildVehicle(depot, kind.loco);
	if (!AIVehicle.IsValidVehicle(train)) { AILog.Warning("Train failed: " + AIError.GetLastErrorString()); return null; }
	for (local i = 0; i < WAGONS; i++) {
		local w = AIVehicle.BuildVehicle(depot, kind.wagon);
		if (AIVehicle.IsValidVehicle(w)) AIVehicle.MoveWagon(w, 0, train, AIVehicle.GetNumWagons(train) - 1);
	}
	AIOrder.AppendOrder(train, AIStation.GetLocation(from_station), AIOrder.OF_NON_STOP_INTERMEDIATE);
	AIOrder.AppendOrder(train, AIStation.GetLocation(to_station), AIOrder.OF_NON_STOP_INTERMEDIATE);
	AIVehicle.StartStopVehicle(train);
	return train;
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
	if (AIVehicle.GetVehicleType(v) == AIVehicle.VT_RAIL) return where + " Express";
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

/*
 * Make every station order of this company's vehicles non-stop, so vehicles only stop at the
 * stations in their orders. Games saved before the AI gave non-stop orders still hold stopping
 * orders, under which road vehicles and trains also stop at every station they pass, including
 * other companies' stations (paying infrastructure sharing fees there when sharing is enabled).
 */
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

	local towns = AITownList();
	towns.Valuate(AITown.GetPopulation);
	towns.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	this.hub = towns.Begin();
	AILog.Info("Hub: " + AITown.GetName(this.hub));

	while (true) {
		try {
			if (this.lines.len() < MAX_SPOKES && AICompany.GetBankBalance(AICompany.COMPANY_SELF) > 40000) this.BuildSpoke();
			this.KeepFeeders();
			this.KeepLinesGrouped();
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(74 * 5);
	}
}

function RailTestAI::BuildSpoke()
{
	local hub_loc = AITown.GetLocation(this.hub);
	local towns = AITownList();
	towns.RemoveItem(this.hub);
	foreach (t, _ in this.tried) towns.RemoveItem(t);
	towns.Valuate(AITown.GetDistanceManhattanToTile, hub_loc);
	towns.KeepBetweenValue(30, 90);
	towns.Valuate(AITown.GetPopulation);
	towns.KeepAboveValue(250);
	towns.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	if (towns.IsEmpty()) { if (this.lines.len() == 0) AILog.Warning("No towns in range of the hub"); this.Sleep(74 * 30); return; }
	local town = towns.Begin();
	this.tried[town] <- true;
	local name = AITown.GetName(town);

	local hub_site = this.FindStationSite(this.hub, AITown.GetLocation(town), this.hub_station);
	local spoke_site = this.FindStationSite(town, hub_loc, null);
	if (hub_site == null || spoke_site == null) { AILog.Info(name + ": no station site"); return; }

	/* Path from the hub exit to the spoke exit, retrying around tiles that fail to build. */
	local path = null;
	this.building = {};
	for (local attempt = 0; attempt < 6; attempt++) {
		path = this.FindPath(hub_site.exit, hub_site.exit_dir, spoke_site.exit, 120000);
		if (path == null) { AILog.Info(name + ": no path"); return; }
		if (attempt == 0) AILog.Info(name + ": path of " + path.len() + " tiles");
		/* Stations first, so the track ends connect to them. */
		if (attempt == 0) {
			local hs = this.BuildStation(hub_site, this.hub_station);
			if (hs == null) return;
			if (this.hub_station == null) this.hub_station = hs;
			if (this.BuildStation(spoke_site, null) == null) return;
		}
		if (this.BuildPath(path, hub_site.platform_end, spoke_site.platform_end)) break;
		path = null;
	}
	if (path == null) { AILog.Info(name + ": gave up laying track"); return; }

	local depot = this.BuildDepot(path);
	if (depot == null) { AILog.Info(name + ": no depot site"); return; }
	local spoke_station = AIStation.GetStationID(spoke_site.tile);
	local train = this.BuildTrain(depot, this.hub_station, spoke_station);
	this.lines.append({ town = town, depot = depot, train = train });
	if (train != null) this.NameLine(train, this.Between(AITown.GetName(this.hub), name) + " Express");
	AILog.Info(name + ": line open" + (train == null ? " (no train)" : ""));

	if (this.lines.len() == 1) this.BuildFeeder(this.hub_station);
	this.BuildFeeder(spoke_station);
}
