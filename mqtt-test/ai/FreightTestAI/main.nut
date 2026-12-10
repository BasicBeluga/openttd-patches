/*
 * FreightTestAI: a small freight AI used to exercise industry sets (default industries, FIRS economies
 * such as Steeltown, ...) for MQTT testing.
 *
 * It looks at industries only through the script API, so it works with any industry set: for every
 * freight cargo it pairs a producing industry with an industry 20 to 70 tiles away that accepts that
 * cargo, puts a truck stop at each, joins them with a road and runs trucks refitted to the cargo
 * (default trucks can be refitted to NewGRF cargos of their cargo class).
 *
 * Production chains: an industry it delivers to is preferred as its next pickup, once it produces,
 * so raw cargo -> secondary industry -> its output gets carried onwards (ore and coal to a steel mill,
 * steel onwards, ...). Every link a chain step opens is logged with its depth.
 *
 * Roads follow its own A* search (orthogonal steps, existing roads preferred, no bridges or tunnels).
 * A tile that fails to build is avoided and the path searched again.
 */

const MAX_RAW_LINKS = 6;   // links from industries we do not deliver to
const MAX_LINKS = 14;       // the rest are left for chain steps
const MIN_DIST = 20;
const MAX_DIST = 70;
const MAX_CHAIN_DIST = 160; // a chain step may go this far when nothing accepts its cargo within MAX_DIST
const START_TRUCKS = 2;
const MAX_TRUCKS = 10;
const DAY = 74;

class FreightTestAI extends AIController {
	road_type = null;
	links = null;      // [{ cargo, src, dst, pickup, drop, depot, engine, depth, added }]
	tried = null;      // "src:dst:cargo" pairs tried
	depth = null;      // industry -> chain depth of the cargo we deliver there (1 = raw cargo)
	blocked = null;    // tiles the pathfinder must avoid (failed builds)
	built = null;      // road tiles laid for the link being built, reusable by its retries
	chains = null;     // cargo -> true when an industry accepting it makes a cargo other industries accept

	constructor() {
		this.links = [];
		this.tried = {};
		this.depth = {};
		this.blocked = {};
		this.built = {};
		this.chains = {};
	}
}

/* ---------- helpers ---------- */

function FreightTestAI::D(dx, dy) { return AIMap.GetTileIndex(dx, dy); }
function FreightTestAI::DirOffset(d) { return [this.D(1, 0), this.D(-1, 0), this.D(0, 1), this.D(0, -1)][d]; }
function FreightTestAI::InMap(t) {
	local x = AIMap.GetTileX(t), y = AIMap.GetTileY(t);
	return x > 1 && y > 1 && x < AIMap.GetMapSizeX() - 2 && y < AIMap.GetMapSizeY() - 2;
}
function FreightTestAI::Join(list)
{
	local s = "";
	foreach (i, v in list) s += (i > 0 ? " " : "") + v;
	return s;
}
function FreightTestAI::Label(c) { return AICargo.GetCargoLabel(c); }
function FreightTestAI::IName(i) { return AIIndustry.GetName(i); }

function FreightTestAI::IsFreight(c)
{
	return AICargo.IsFreight(c) && !AICargo.HasCargoClass(c, AICargo.CC_PASSENGERS) && !AICargo.HasCargoClass(c, AICargo.CC_MAIL);
}

/* A road tile that trucks can drive along and we may connect to. */
function FreightTestAI::IsPlainRoad(t)
{
	return AIRoad.IsRoadTile(t) && !AIRoad.IsRoadStationTile(t) && !AIRoad.IsRoadDepotTile(t) &&
			!AIBridge.IsBridgeTile(t) && !AITunnel.IsTunnelTile(t);
}

/* Cost of entering tile t, or null if impassable. */
function FreightTestAI::StepCost(t)
{
	if (!this.InMap(t) || (t in this.blocked)) return null;
	if (t in this.built) return 1;
	if (this.IsPlainRoad(t)) return AIRail.IsLevelCrossingTile(t) ? 4 : 1;
	if (!AITile.IsBuildable(t)) return null;
	local slope = AITile.GetSlope(t);
	if (AITile.IsSteepSlope(slope)) return null;
	return slope == AITile.SLOPE_FLAT ? 3 : 5;
}

/* A* over tiles from `start` to `goal`; turns cost extra. Returns the tile list, or null. */
function FreightTestAI::FindPath(start, goal, max_nodes)
{
	local queue = AIPriorityQueue();
	local best = {};
	local came_from = {};
	local k0 = start * 4;
	best[k0] <- 0;
	came_from[k0] <- null;
	queue.Insert(k0, AIMap.DistanceManhattan(start, goal) * 2);
	local nodes = 0;
	while (!queue.IsEmpty() && nodes < max_nodes) {
		local k = queue.Pop();
		local t = k / 4, d = k % 4;
		nodes++;
		if (t == goal) {
			local path = [];
			local last = null;
			for (local c = k; c != null; c = came_from[c]) {
				if (c / 4 != last) path.insert(0, c / 4);
				last = c / 4;
			}
			return path;
		}
		local g = best[k];
		for (local nd = 0; nd < 4; nd++) {
			local nt = t + this.DirOffset(nd);
			local c = (nt == goal) ? 1 : this.StepCost(nt);
			if (c == null) continue;
			if (nd != d && t != start) c += 2;
			local nk = nt * 4 + nd;
			local ng = g + c;
			if ((nk in best) && best[nk] <= ng) continue;
			best[nk] <- ng;
			came_from[nk] <- k;
			queue.Insert(nk, ng + AIMap.DistanceManhattan(nt, goal) * 2);
		}
	}
	return null;
}

/* Build road along the path; true, or blocks the failing tile and returns false. */
function FreightTestAI::BuildPath(path)
{
	for (local i = 0; i + 1 < path.len(); i++) {
		local a = path[i], b = path[i + 1];
		if (AIRoad.AreRoadTilesConnected(a, b)) { this.built[a] <- true; this.built[b] <- true; continue; }
		if (AIRoad.BuildRoad(a, b)) { this.built[a] <- true; this.built[b] <- true; continue; }
		local err = AIError.GetLastError();
		if (err == AIError.ERR_ALREADY_BUILT) continue;
		if (err == AIError.ERR_NOT_ENOUGH_CASH) { this.Sleep(DAY * 5); i--; continue; }
		if (err == AIError.ERR_VEHICLE_IN_THE_WAY) { this.Sleep(10); i--; continue; }
		local bad = (b in this.built) ? a : b;
		AILog.Info("Road failed at " + AIMap.GetTileX(bad) + "," + AIMap.GetTileY(bad) + ": " + AIError.GetLastErrorString());
		this.blocked[bad] <- true;
		return false;
	}
	return true;
}

/*
 * A truck bay stop within catchment of the industry: `tiles` are candidate tiles (producing or
 * accepting), tried nearest to `towards` first. Returns { tile, front } (front: entrance tile), or null.
 */
function FreightTestAI::FindStopSite(tiles, towards, accept_cargo)
{
	local radius = AIStation.GetCoverageRadius(AIStation.STATION_TRUCK_STOP);
	tiles.Valuate(AITile.IsBuildable); tiles.KeepValue(1);
	tiles.Valuate(AITile.GetSlope); tiles.KeepValue(AITile.SLOPE_FLAT);
	if (accept_cargo != null) {
		tiles.Valuate(AITile.GetCargoAcceptance, accept_cargo, 1, 1, radius);
		tiles.KeepAboveValue(7);
	}
	tiles.Valuate(AIMap.DistanceManhattan, towards);
	tiles.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	foreach (t, _ in tiles) {
		local fronts = AIList();
		for (local d = 0; d < 4; d++) {
			local f = t + this.DirOffset(d);
			if (this.InMap(f)) fronts.AddItem(f, AIMap.DistanceManhattan(f, towards));
		}
		fronts.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
		foreach (f, _ in fronts) {
			/* The entrance must take a road into the stop: existing road, or flat buildable land. */
			if (!this.IsPlainRoad(f) && (!AITile.IsBuildable(f) || AITile.GetSlope(f) != AITile.SLOPE_FLAT)) continue;
			local test = AITestMode();
			if (!AIRoad.BuildRoadStation(t, f, AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW)) continue;
			return { tile = t, front = f };
		}
	}
	return null;
}

function FreightTestAI::BuildStop(site)
{
	if (!AIRoad.BuildRoadStation(site.tile, site.front, AIRoad.ROADVEHTYPE_TRUCK, AIStation.STATION_NEW)) {
		AILog.Warning("Truck stop failed: " + AIError.GetLastErrorString());
		return false;
	}
	if (!AIRoad.AreRoadTilesConnected(site.tile, site.front) && !AIRoad.BuildRoad(site.front, site.tile)) {
		AILog.Warning("Truck stop entrance failed: " + AIError.GetLastErrorString());
	}
	return true;
}

/* A road depot beside the path, near its start, connected to it. */
function FreightTestAI::BuildDepot(path)
{
	for (local i = 1; i < min(path.len() - 1, 20); i++) {
		local t = path[i];
		if (!AIRoad.IsRoadTile(t) || AIRail.IsLevelCrossingTile(t)) continue;
		for (local d = 0; d < 4; d++) {
			local dt = t + this.DirOffset(d);
			if (!AITile.IsBuildable(dt) || AITile.GetSlope(dt) != AITile.SLOPE_FLAT) continue;
			if (!AIRoad.BuildRoadDepot(dt, t)) continue;
			if (AIRoad.BuildRoad(dt, t)) return dt;
			AITile.DemolishTile(dt);
		}
	}
	return null;
}

/* Best truck for a cargo: refittable to it, fastest times biggest. */
function FreightTestAI::PickTruck(cargo)
{
	local list = AIEngineList(AIVehicle.VT_ROAD);
	list.Valuate(AIEngine.IsBuildable); list.KeepValue(1);
	list.Valuate(AIEngine.HasPowerOnRoad, this.road_type); list.KeepValue(1);
	list.Valuate(AIEngine.CanRefitCargo, cargo); list.KeepValue(1);
	if (list.IsEmpty()) return null;
	list.Valuate(AIEngine.GetMaxSpeed);
	list.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	return list.Begin();
}

function FreightTestAI::BuildTruck(link, share)
{
	local v = AIVehicle.BuildVehicleWithRefit(link.depot, link.engine, link.cargo);
	if (!AIVehicle.IsValidVehicle(v)) {
		AILog.Warning(this.Label(link.cargo) + " truck failed: " + AIError.GetLastErrorString());
		return null;
	}
	if (share == null) {
		AIOrder.AppendOrder(v, link.pickup, AIOrder.OF_NON_STOP_INTERMEDIATE | AIOrder.OF_FULL_LOAD_ANY);
		AIOrder.AppendOrder(v, link.drop, AIOrder.OF_NON_STOP_INTERMEDIATE | AIOrder.OF_UNLOAD | AIOrder.OF_NO_LOAD);
	} else {
		AIOrder.ShareOrders(v, share);
	}
	AIVehicle.StartStopVehicle(v);
	return v;
}

/* ---------- choosing links ---------- */

/* Whether an industry produces a cargo that some industry accepts, so delivering to it can start a chain step. */
function FreightTestAI::ContinuesChain(industry)
{
	foreach (c, _ in AICargoList_IndustryProducing(industry)) {
		if (this.IsFreight(c) && !AIIndustryList_CargoAccepting(c).IsEmpty()) return true;
	}
	return false;
}

/* From the industry types: cargos accepted by a type that produces a cargo another type accepts. */
function FreightTestAI::FindChainCargos()
{
	local accepted_by_industry = {};
	foreach (t, _ in AIIndustryTypeList()) {
		foreach (c, _ in AIIndustryType.GetAcceptedCargo(t)) accepted_by_industry[c] <- true;
	}
	local names = [];
	foreach (t, _ in AIIndustryTypeList()) {
		/* Feeds a chain when it makes a cargo it does not accept itself (banks: valuables in and out) that industries accept. */
		local own = AIIndustryType.GetAcceptedCargo(t);
		local feeds = false;
		foreach (c, _ in AIIndustryType.GetProducedCargo(t)) if (this.IsFreight(c) && !own.HasItem(c) && (c in accepted_by_industry)) feeds = true;
		if (!feeds) continue;
		foreach (c, _ in AIIndustryType.GetAcceptedCargo(t)) {
			if (!this.IsFreight(c) || (c in this.chains)) continue;
			this.chains[c] <- true;
			names.append(this.Label(c));
		}
	}
	AILog.Info("Cargos that feed a production chain: " + this.Join(names));
}

/*
 * Candidate pickups, best first: industries we deliver to (deepest chain first) once they produce,
 * then raw producers by last month's production. Each candidate is { src, cargo, depth, score }.
 */
function FreightTestAI::Candidates()
{
	local out = [];
	local raw = 0;
	foreach (l in this.links) if (l.depth == 1) raw++;
	foreach (c, _ in AICargoList()) {
		if (!this.IsFreight(c)) continue;
		local producers = AIIndustryList_CargoProducing(c);
		foreach (i, _ in producers) {
			local prod = AIIndustry.GetLastMonthProduction(i, c);
			if (prod <= 0) continue;
			local served_by_us = false;
			foreach (l in this.links) if (l.src == i && l.cargo == c) served_by_us = true;
			if (served_by_us) continue;
			if (AIIndustry.GetLastMonthTransportedPercentage(i, c) > 50) continue; // someone else has it
			local d = (i in this.depth) ? this.depth[i] + 1 : 1;
			if (d == 1 && raw >= MAX_RAW_LINKS) continue;
			/* Chain steps first; raw cargo that can feed a chain before raw cargo that ends at its first stop. */
			local score = d > 1 ? prod * 1000 * d : prod * ((c in this.chains) ? 4 : 1);
			out.append({ src = i, cargo = c, depth = d, score = score });
		}
	}
	out.sort(function(a, b) { return b.score > a.score ? 1 : (b.score < a.score ? -1 : 0); });
	return out;
}

/*
 * Accepting industries for cargo from src, MIN_DIST to max_dist tiles away, best first: closest to 45 tiles,
 * preferring ones whose output industries accept.
 */
function FreightTestAI::Destinations(src, cargo, max_dist)
{
	local loc = AIIndustry.GetLocation(src);
	local list = AIIndustryList_CargoAccepting(cargo);
	list.RemoveItem(src);
	list.Valuate(AIIndustry.GetDistanceManhattanToTile, loc);
	list.KeepBetweenValue(MIN_DIST - 1, max_dist + 1);
	local out = [];
	foreach (i, dist in list) {
		if (AIIndustry.IsCargoAccepted(i, cargo) != AIIndustry.CAS_ACCEPTED) continue;
		if ((src + ":" + i + ":" + cargo) in this.tried) continue;
		local score = (dist > 45 ? dist - 45 : 45 - dist) - (this.ContinuesChain(i) ? 30 : 0);
		out.append({ dst = i, score = score });
	}
	out.sort(function(a, b) { return a.score > b.score ? 1 : (a.score < b.score ? -1 : 0); });
	return out;
}

function FreightTestAI::BuildNextLink()
{
	foreach (cand in this.Candidates()) {
		local engine = this.PickTruck(cand.cargo);
		if (engine == null) continue; // no truck for this cargo: needs a vehicle set
		local dests = this.Destinations(cand.src, cand.cargo, MAX_DIST);
		/* In sets like FIRS a chain's next industry is often far away (one blast furnace on the map): go further for it. */
		if (dests.len() == 0 && cand.depth > 1) dests = this.Destinations(cand.src, cand.cargo, MAX_CHAIN_DIST);
		foreach (dst in dests) {
			this.tried[cand.src + ":" + dst.dst + ":" + cand.cargo] <- true;
			if (this.BuildLink(cand.src, dst.dst, cand.cargo, engine, cand.depth)) return true;
			if (AICompany.GetBankBalance(AICompany.COMPANY_SELF) < 15000) return false;
		}
	}
	return false;
}

function FreightTestAI::BuildLink(src, dst, cargo, engine, depth)
{
	local radius = AIStation.GetCoverageRadius(AIStation.STATION_TRUCK_STOP);
	local name = this.Label(cargo) + " " + this.IName(src) + " -> " + this.IName(dst);
	local src_loc = AIIndustry.GetLocation(src), dst_loc = AIIndustry.GetLocation(dst);
	local a = this.FindStopSite(AITileList_IndustryProducing(src, radius), dst_loc, null);
	local b = this.FindStopSite(AITileList_IndustryAccepting(dst, radius), src_loc, cargo);
	if (a == null || b == null) { AILog.Info(name + ": no truck stop site"); return false; }

	/* Stops first, so the road cannot run over their tiles; they are removed again if the link fails. */
	if (!this.BuildStop(a)) return false;
	if (!this.BuildStop(b)) { AIRoad.RemoveRoadStation(a.tile); return false; }
	local path = null;
	this.built = {};
	for (local attempt = 0; attempt < 6 && path == null; attempt++) {
		path = this.FindPath(a.front, b.front, 60000 + 2500 * AIMap.DistanceManhattan(a.front, b.front));
		if (path == null) { AILog.Info(name + ": no road path"); break; }
		if (!this.BuildPath(path)) path = null;
	}
	local depot = path == null ? null : this.BuildDepot(path);
	if (depot == null) {
		AILog.Info(name + (path == null ? ": gave up building road" : ": no depot site"));
		AIRoad.RemoveRoadStation(a.tile);
		AIRoad.RemoveRoadStation(b.tile);
		return false;
	}

	local link = { cargo = cargo, src = src, dst = dst, pickup = a.tile, drop = b.tile, depot = depot,
			engine = engine, depth = depth, added = AIDate.GetCurrentDate() };
	local first = null;
	for (local n = 0; n < START_TRUCKS; n++) {
		local v = this.BuildTruck(link, first);
		if (v == null) break;
		if (first == null) first = v;
	}
	if (first == null) return false;
	this.links.append(link);
	this.NameStop(a.tile, this.IName(src));
	this.NameStop(b.tile, this.IName(dst));
	this.NameLine(first, AICargo.GetName(cargo) + " " + this.Short(AITown.GetName(AITile.GetClosestTown(src_loc)), 14) +
			" to " + this.Short(this.IName(dst), 26));
	if (!(dst in this.depth) || this.depth[dst] < depth) this.depth[dst] <- depth;
	AILog.Info(name + ": open, chain step " + depth + ", road " + path.len() + " tiles, truck " + AIEngine.GetName(engine));
	return true;
}

/* ---------- running links ---------- */

function FreightTestAI::TrucksOf(link)
{
	local list = AIVehicleList_Station(AIStation.GetStationID(link.pickup));
	list.Valuate(AIVehicle.GetVehicleType); list.KeepValue(AIVehicle.VT_ROAD);
	list.Valuate(AIVehicle.GetState); list.RemoveValue(AIVehicle.VS_CRASHED);
	return list;
}

/* Add a truck where cargo piles up, replace trucks lost at level crossings. At most one per link per check. */
function FreightTestAI::ManageLinks()
{
	local today = AIDate.GetCurrentDate();
	foreach (link in this.links) {
		local trucks = this.TrucksOf(link);
		local n = trucks.Count();
		local share = trucks.IsEmpty() ? null : trucks.Begin();
		local waiting = AIStation.GetCargoWaiting(AIStation.GetStationID(link.pickup), link.cargo);
		local cap = share == null ? 20 : max(1, AIVehicle.GetCapacity(share, link.cargo));
		local want = n < START_TRUCKS || (waiting > cap * 2 && n < MAX_TRUCKS && today - link.added > 20);
		if (!want) continue;
		if (AICompany.GetBankBalance(AICompany.COMPANY_SELF) < 10000) return;
		if (this.BuildTruck(link, share) != null) link.added = today;
	}
}

/* Log the open links as cargo@chain step. */
function FreightTestAI::ReportChains()
{
	local lines = [];
	foreach (link in this.links) lines.append(this.Label(link.cargo) + "@" + link.depth);
	AILog.Info("Links: " + lines.len() + " [" + this.Join(lines) + "]");
}

/* ---------- line names ---------- */

/* A town or industry name cut to at most n bytes, ending in "." when cut, never inside a UTF-8 character. */
function FreightTestAI::Short(s, n)
{
	if (s.len() <= n) return s;
	local cut = n - 1;
	while (cut > 0 && (s[cut] & 0xC0) == 0x80) cut--;
	return s.slice(0, cut) + ".";
}

/* "A-B" for two places, or just "A" when both are the same; each name kept short enough for a line name. */
function FreightTestAI::Between(a, b)
{
	return a == b ? this.Short(a, 24) : this.Short(a, 16) + "-" + this.Short(b, 16);
}

/*
 * Put a line's vehicle in a new group named after the line, so the game's group list and the MQTT
 * dashboard show the line by name instead of by its stops. Names are kept unique within the company:
 * a second "Foo Circular" becomes "Foo Circular 2". Vehicles added to the line later join the group
 * in KeepLinesGrouped.
 */
function FreightTestAI::NameLine(vehicle, name)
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
function FreightTestAI::KeepLinesGrouped()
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
function FreightTestAI::GuessLineName(v)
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

/*
 * Name a truck stop after the industry it serves ("Fooville Coal Mine") rather than leaving the game's
 * "Fooville Mines" style name, which says little about which industry it is. Station names are unique
 * across all companies, so a name already in use is tried with " Yard" after it, then left alone.
 */
function FreightTestAI::NameStop(tile, name)
{
	local st = AIStation.GetStationID(tile);
	if (!AIStation.IsValidStation(st)) return;
	name = this.Short(name, 30);
	local cur = AIBaseStation.GetName(st);
	if (cur == name || cur == name + " Yard") return;
	if (!AIBaseStation.SetName(st, name)) AIBaseStation.SetName(st, name + " Yard");
}

/* ---------- main ---------- */

/*
 * Make every station order of this company's vehicles non-stop, so vehicles only stop at the
 * stations in their orders. Games saved before the AI gave non-stop orders still hold stopping
 * orders, under which road vehicles and trains also stop at every station they pass, including
 * other companies' stations (paying infrastructure sharing fees there when sharing is enabled).
 */
function FreightTestAI::MakeOrdersNonStop()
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

function FreightTestAI::Start()
{
	if (AICompany.GetName(AICompany.COMPANY_SELF).find("FreightTest") == null) {
		local i = 1;
		while (!AICompany.SetName("FreightTest #" + i)) i++;
	}
	foreach (rt, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_ROAD)) { this.road_type = rt; break; }
	AIRoad.SetCurrentRoadType(this.road_type);
	this.MakeOrdersNonStop();
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());
	AICompany.SetAutoRenewStatus(true);

	local cargos = [];
	foreach (c, _ in AICargoList()) if (this.IsFreight(c)) cargos.append(this.Label(c) + (this.PickTruck(c) == null ? "(no truck)" : ""));
	AILog.Info("Freight cargos: " + this.Join(cargos));
	this.FindChainCargos();

	local last_report = 0;
	while (true) {
		try {
			if (this.links.len() < MAX_LINKS && AICompany.GetBankBalance(AICompany.COMPANY_SELF) > 30000) {
				if (!this.BuildNextLink()) this.Sleep(DAY * 30);
			}
			this.ManageLinks();
			this.KeepLinesGrouped();
			if (AIDate.GetCurrentDate() - last_report > 180) { this.ReportChains(); last_report = AIDate.GetCurrentDate(); }
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(DAY * 3);
	}
}
