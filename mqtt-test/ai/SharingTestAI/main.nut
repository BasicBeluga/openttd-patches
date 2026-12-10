/*
 * SharingTestAI: generates infrastructure sharing fees for MQTT testing.
 * It builds no stations of its own. It links two towns where other companies have drive-through
 * bus stops: it builds a road between them where there is none, a depot, and a few buses running
 * non-stop between one of those stops in each town, so it pays road sharing fees at exactly
 * those stops (to one or two companies). Needs road sharing enabled (economy.infrastructure_sharing[1]).
 *
 * Road vehicles pay a fee for every day they spend in another company's station (economy.sharing_fee[1],
 * by default 100 a day). A short line within one town pays more in fees than it earns, and its owner goes
 * bankrupt within a few years. A line between towns pays the same fees per stop visit but earns far more
 * per passenger. Even so, a full bus earns about 3000 a year before fees and pays about 5000 at the default
 * fee, so mqtt-test/run.sh lowers the fee (SHARING_FEE). To keep paying fees for a whole test run, the AI also:
 * - borrows only while building and repays down to a cash reserve, so it pays little interest
 *   (and, with cash above its loan, pays fees even with economy.sharing_payment_in_debt off);
 * - when cash runs low, borrows to cover it and, at its loan limit, sells the worst bus of a line
 *   with more than one, so every line keeps one bus paying fees.
 */

const MAX_LINES = 3;
const BUSES_PER_LINE = 2;
const MIN_TOWN_DISTANCE = 20; // tiles between the two towns of a line
const MAX_TOWN_DISTANCE = 60;  // further costs more road than the line earns back
const TOWN_RADIUS = 16;       // tiles around a town centre searched for other companies' stops
const CASH_RESERVE = 20000;   // repay the loan down to this balance
const CASH_LOW = 5000;        // below this, borrow; at the loan limit, sell buses
const DAY = 74;

class SharingTestAI extends AIController {
	used = null;     // town -> true for towns a line already serves
	tried = null;    // "townA:townB" pairs tried
	selling = null;  // vehicles sent to their depot to be sold
	blocked = null;  // tiles the pathfinder must avoid (failed builds)
	built = null;    // road tiles laid for the line being built, reusable by its retries

	constructor() { this.used = {}; this.tried = {}; this.selling = {}; this.blocked = {}; this.built = {}; }
}

/* ---------- helpers ---------- */

function SharingTestAI::D(dx, dy) { return AIMap.GetTileIndex(dx, dy); }
function SharingTestAI::DirOffset(d) { return [this.D(1, 0), this.D(-1, 0), this.D(0, 1), this.D(0, -1)][d]; }
function SharingTestAI::InMap(t) {
	local x = AIMap.GetTileX(t), y = AIMap.GetTileY(t);
	return x > 1 && y > 1 && x < AIMap.GetMapSizeX() - 2 && y < AIMap.GetMapSizeY() - 2;
}

function SharingTestAI::PickEngine()
{
	local pax = null;
	foreach (c, _ in AICargoList()) {
		if (AICargo.HasCargoClass(c, AICargo.CC_PASSENGERS)) { pax = c; break; }
	}
	local list = AIEngineList(AIVehicle.VT_ROAD);
	list.Valuate(AIEngine.IsBuildable); list.KeepValue(1);
	list.Valuate(AIEngine.GetCargoType); list.KeepValue(pax);
	list.Valuate(AIEngine.HasPowerOnRoad, AIRoad.GetCurrentRoadType()); list.KeepValue(1);
	list.Valuate(AIEngine.GetCapacity); list.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	return list.IsEmpty() ? null : list.Begin();
}

function SharingTestAI::BuildDepotNear(stop)
{
	local offsets = [AIMap.GetTileIndex(1, 0), AIMap.GetTileIndex(-1, 0), AIMap.GetTileIndex(0, 1), AIMap.GetTileIndex(0, -1)];
	local roads = AITileList();
	roads.AddRectangle(stop - AIMap.GetTileIndex(6, 6), stop + AIMap.GetTileIndex(6, 6));
	roads.Valuate(AIRoad.IsRoadTile); roads.KeepValue(1);
	roads.Valuate(AIMap.DistanceManhattan, stop); roads.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
	foreach (road, _ in roads) {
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

/* ---------- roads (the pathfinder of FreightTestAI) ---------- */

/* A road tile that buses can drive along and we may connect to. */
function SharingTestAI::IsPlainRoad(t)
{
	return AIRoad.IsRoadTile(t) && !AIRoad.IsRoadStationTile(t) && !AIRoad.IsRoadDepotTile(t) &&
			!AIBridge.IsBridgeTile(t) && !AITunnel.IsTunnelTile(t);
}

/* Cost of entering tile t, or null if impassable: existing road is cheap, so the path follows it. */
function SharingTestAI::StepCost(t)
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
function SharingTestAI::FindPath(start, goal, max_nodes)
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
function SharingTestAI::BuildPath(path)
{
	for (local i = 0; i + 1 < path.len(); i++) {
		local a = path[i], b = path[i + 1];
		if (AIRoad.AreRoadTilesConnected(a, b)) { this.built[a] <- true; this.built[b] <- true; continue; }
		if (AIRoad.BuildRoad(a, b)) { this.built[a] <- true; this.built[b] <- true; continue; }
		local err = AIError.GetLastError();
		if (err == AIError.ERR_ALREADY_BUILT) continue;
		if (err == AIError.ERR_NOT_ENOUGH_CASH) return false;
		if (err == AIError.ERR_VEHICLE_IN_THE_WAY) { this.Sleep(10); i--; continue; }
		local bad = (b in this.built) ? a : b;
		this.blocked[bad] <- true;
		return false;
	}
	return true;
}

/* A plain road tile a drive-through stop connects to, to start or end a path at. */
function SharingTestAI::StopEntrance(stop)
{
	for (local d = 0; d < 4; d++) {
		local t = stop + this.DirOffset(d);
		if (this.IsPlainRoad(t) && AIRoad.AreRoadTilesConnected(stop, t)) return t;
	}
	return null;
}

/* Connect the two stops by road, building what is missing. */
function SharingTestAI::Connect(a, b)
{
	local from = this.StopEntrance(a), to = this.StopEntrance(b);
	if (from == null || to == null) return false;
	this.built = {};
	for (local attempt = 0; attempt < 6; attempt++) {
		local path = this.FindPath(from, to, 60000 + 2500 * AIMap.DistanceManhattan(from, to));
		if (path == null) return false;
		if (this.BuildPath(path)) return true;
		if (AIError.GetLastError() == AIError.ERR_NOT_ENOUGH_CASH) return false;
	}
	return false;
}

/* ---------- lines ---------- */

/*
 * Other companies' drive-through bus stops near town centres, as { town: { station id: tile } }.
 * Only the area around each town is searched: scanning every tile of a large map (up to 4096x4096)
 * would take the AI far too long.
 */
function SharingTestAI::ForeignStops()
{
	local me = AICompany.ResolveCompanyID(AICompany.COMPANY_SELF);
	local found = {};
	local max_x = AIMap.GetMapSizeX() - 2, max_y = AIMap.GetMapSizeY() - 2;
	foreach (town, _ in AITownList()) {
		local c = AITown.GetLocation(town);
		local x = AIMap.GetTileX(c), y = AIMap.GetTileY(c);
		local tiles = AITileList();
		tiles.AddRectangle(AIMap.GetTileIndex(max(1, x - TOWN_RADIUS), max(1, y - TOWN_RADIUS)),
				AIMap.GetTileIndex(min(max_x, x + TOWN_RADIUS), min(max_y, y + TOWN_RADIUS)));
		tiles.Valuate(AIRoad.IsDriveThroughRoadStationTile); tiles.KeepValue(1);
		foreach (t, _ in tiles) {
			if (AITile.GetOwner(t) == me || AITile.GetClosestTown(t) != town) continue;
			if (!(town in found)) found[town] <- {};
			found[town][AIStation.GetStationID(t)] <- t;
		}
	}
	return found;
}

/* The stop of `stops` nearest to `tile`. */
function SharingTestAI::NearestStop(stops, tile)
{
	local best = null;
	foreach (_, t in stops) {
		if (best == null || AIMap.DistanceManhattan(t, tile) < AIMap.DistanceManhattan(best, tile)) best = t;
	}
	return best;
}

/* Open a line between two towns with other companies' stops, nearest pairs of towns first. */
function SharingTestAI::BuildNextLine()
{
	local stops = this.ForeignStops();
	local pairs = [];
	foreach (a, sa in stops) {
		if (a in this.used) continue;
		foreach (b, sb in stops) {
			if (b <= a || (b in this.used) || ((a + ":" + b) in this.tried)) continue;
			local d = AIMap.DistanceManhattan(AITown.GetLocation(a), AITown.GetLocation(b));
			if (d >= MIN_TOWN_DISTANCE && d <= MAX_TOWN_DISTANCE) pairs.append({ a = a, b = b, d = d });
		}
	}
	pairs.sort(function(x, y) { return x.d - y.d; });
	foreach (p in pairs) {
		this.tried[p.a + ":" + p.b] <- true;
		/* The stops facing each other, so the line needs the least new road. */
		local sa = this.NearestStop(stops[p.a], AITown.GetLocation(p.b));
		local sb = this.NearestStop(stops[p.b], AITown.GetLocation(p.a));
		if (this.ServeStops(p.a, sa, p.b, sb)) return true;
	}
	return false;
}

function SharingTestAI::ServeStops(town_a, a, town_b, b)
{
	local name = this.Between(AITown.GetName(town_a), AITown.GetName(town_b)) + " Shared Express";
	local engine = this.PickEngine();
	if (engine == null) return false;
	if (!this.Connect(a, b)) { AILog.Info(name + ": no road between the stops"); return false; }
	local depot = this.BuildDepotNear(a);
	if (depot == null) depot = this.BuildDepotNear(b);
	if (depot == null) { AILog.Info(name + ": no depot site"); return false; }
	local first = null;
	for (local i = 0; i < BUSES_PER_LINE; i++) {
		local v = AIVehicle.BuildVehicle(depot, engine);
		if (!AIVehicle.IsValidVehicle(v)) break;
		if (first == null) {
			if (!AIOrder.AppendOrder(v, a, AIOrder.OF_NON_STOP_INTERMEDIATE) ||
					!AIOrder.AppendOrder(v, b, AIOrder.OF_NON_STOP_INTERMEDIATE)) {
				AILog.Warning("Orders refused (is road sharing on?): " + AIError.GetLastErrorString());
				AIVehicle.SellVehicle(v);
				break;
			}
			first = v;
		} else {
			AIOrder.ShareOrders(v, first);
		}
		AIVehicle.StartStopVehicle(v);
	}
	if (first == null) return false;
	this.used[town_a] <- true;
	this.used[town_b] <- true;
	this.NameLine(first, name);
	/* AIStation.GetName only names this company's stations, so name the companies instead. */
	AILog.Info("Running " + AIVehicleList_SharedOrders(first).Count() + " buses between bus stops of company " +
			AITile.GetOwner(a) + " and company " + AITile.GetOwner(b));
	return true;
}

/* ---------- line names ---------- */

/* A town or industry name cut to at most n bytes, ending in "." when cut, never inside a UTF-8 character. */
function SharingTestAI::Short(s, n)
{
	if (s.len() <= n) return s;
	local cut = n - 1;
	while (cut > 0 && (s[cut] & 0xC0) == 0x80) cut--;
	return s.slice(0, cut) + ".";
}

/* "A-B" for two places, or just "A" when both are the same; each name kept short enough for a line name. */
function SharingTestAI::Between(a, b)
{
	return a == b ? this.Short(a, 24) : this.Short(a, 16) + "-" + this.Short(b, 16);
}

/*
 * Put a line's vehicle in a new group named after the line, so the game's group list and the MQTT
 * dashboard show the line by name instead of by its stops. Names are kept unique within the company:
 * a second "Foo Circular" becomes "Foo Circular 2". Vehicles added to the line later join the group
 * in KeepLinesGrouped.
 */
function SharingTestAI::NameLine(vehicle, name)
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
function SharingTestAI::KeepLinesGrouped()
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
function SharingTestAI::GuessLineName(v)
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

/* ---------- money ---------- */

/* Borrow, within the loan limit, until the bank balance is at least 'want'. */
function SharingTestAI::Borrow(want)
{
	local short = want - AICompany.GetBankBalance(AICompany.COMPANY_SELF);
	if (short <= 0) return;
	local step = AICompany.GetLoanInterval();
	local loan = AICompany.GetLoanAmount() + (short + step - 1) / step * step;
	AICompany.SetLoanAmount(min(loan, AICompany.GetMaxLoanAmount()));
}

/* Repay the loan down to a balance of CASH_RESERVE, so the AI pays as little interest as it can. */
function SharingTestAI::Repay()
{
	local step = AICompany.GetLoanInterval();
	local spare = (AICompany.GetBankBalance(AICompany.COMPANY_SELF) - CASH_RESERVE) / step * step;
	if (spare <= 0 || AICompany.GetLoanAmount() == 0) return;
	AICompany.SetLoanAmount(max(0, AICompany.GetLoanAmount() - spare));
}

/*
 * Stay solvent: sell buses that reached their depot; when cash is low borrow, and at the loan limit send
 * the bus with the lowest profit on a line with more than one bus to its depot to be sold.
 */
function SharingTestAI::ManageMoney()
{
	foreach (v, _ in this.selling) {
		if (!AIVehicle.IsValidVehicle(v)) { delete this.selling[v]; continue; }
		if (AIVehicle.IsStoppedInDepot(v) && AIVehicle.SellVehicle(v)) { delete this.selling[v]; AILog.Info("Sold a bus to save money"); }
	}
	if (AICompany.GetBankBalance(AICompany.COMPANY_SELF) >= CASH_LOW) { this.Repay(); return; }
	this.Borrow(CASH_RESERVE);
	if (AICompany.GetBankBalance(AICompany.COMPANY_SELF) >= CASH_LOW || this.selling.len() > 0) return;
	local worst = null, worst_profit = 0;
	foreach (v, _ in AIVehicleList()) {
		if (AIVehicleList_SharedOrders(v).Count() < 2) continue;
		local p = AIVehicle.GetProfitLastYear(v) + AIVehicle.GetProfitThisYear(v);
		if (worst == null || p < worst_profit) { worst = v; worst_profit = p; }
	}
	if (worst != null && AIVehicle.SendVehicleToDepot(worst)) {
		this.selling[worst] <- true;
		AILog.Info("Cash low: selling bus " + AIVehicle.GetUnitNumber(worst));
	}
}

/* ---------- running lines ---------- */

/* Whether a vehicle's line still has both its stops: a company that goes bankrupt takes its stations with it. */
function SharingTestAI::LineIntact(v)
{
	local stops = 0;
	for (local i = 0; i < AIOrder.GetOrderCount(v); i++) {
		if (AIOrder.IsGotoStationOrder(v, i) && AIRoad.IsRoadStationTile(AIOrder.GetOrderDestination(v, i))) stops++;
	}
	return stops >= 2;
}

/*
 * Sell the buses of lines that lost a stop, and recount the lines still running and the towns they serve,
 * so a new line can replace a lost one. Returns the number of lines.
 */
function SharingTestAI::CheckLines()
{
	this.used = {};
	local lines = {};
	foreach (v, _ in AIVehicleList()) {
		if (v in this.selling) continue;
		if (!this.LineIntact(v)) {
			if (AIVehicle.SendVehicleToDepot(v) || AIVehicle.IsStoppedInDepot(v)) {
				this.selling[v] <- true;
				AILog.Info("Bus " + AIVehicle.GetUnitNumber(v) + " lost a stop of its line: selling it");
			}
			continue;
		}
		for (local i = 0; i < AIOrder.GetOrderCount(v); i++) {
			if (AIOrder.IsGotoStationOrder(v, i)) this.used[AITile.GetClosestTown(AIOrder.GetOrderDestination(v, i))] <- true;
		}
		local first = AIVehicleList_SharedOrders(v).Begin();
		lines[first] <- true;
	}
	return lines.len();
}

function SharingTestAI::Start()
{
	if (AICompany.GetName(AICompany.COMPANY_SELF).find("SharingTest") == null) {
		local i = 1;
		while (!AICompany.SetName("SharingTest #" + i)) i++;
	}
	foreach (rt, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_ROAD)) { AIRoad.SetCurrentRoadType(rt); break; }

	while (true) {
		try {
			/* Also counts the lines already running when resumed from a savegame. */
			if (this.CheckLines() < MAX_LINES) {
				this.Borrow(AICompany.GetMaxLoanAmount());
				if (!this.BuildNextLine()) this.Sleep(DAY * 30);
			}
			this.KeepLinesGrouped();
			this.ManageMoney();
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(DAY * 5);
	}
}
