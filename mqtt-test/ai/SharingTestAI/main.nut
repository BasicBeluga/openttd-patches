/*
 * SharingTestAI: generates infrastructure sharing fees for MQTT testing.
 * It builds no stations of its own. In towns where another company has at least two
 * drive-through bus stops, it builds a depot and runs a few buses between two of those
 * stops, with non-stop orders, so it pays road sharing fees at exactly those stops.
 * Needs road sharing enabled (economy.infrastructure_sharing[1]); companies with less cash
 * than loan only pay with economy.sharing_payment_in_debt on, and this AI takes its full loan.
 */

const MAX_LINES = 3;
const BUSES_PER_LINE = 3;

class SharingTestAI extends AIController {
	done = null; // "owner/town" keys already served

	constructor() { this.done = {}; }
}

function SharingTestAI::Key(stop_tile)
{
	return AITile.GetOwner(stop_tile) + "/" + AITile.GetClosestTown(stop_tile);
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

/* Other companies' drive-through bus stops, as { "owner/town": { station id: tile } } */
function SharingTestAI::ForeignStops()
{
	local me = AICompany.ResolveCompanyID(AICompany.COMPANY_SELF);
	local tiles = AITileList();
	tiles.AddRectangle(AIMap.GetTileIndex(1, 1), AIMap.GetTileIndex(AIMap.GetMapSizeX() - 2, AIMap.GetMapSizeY() - 2));
	tiles.Valuate(AIRoad.IsDriveThroughRoadStationTile); tiles.KeepValue(1);
	local groups = {};
	foreach (t, _ in tiles) {
		if (AITile.GetOwner(t) == me) continue;
		local key = this.Key(t);
		if (!(key in groups)) groups[key] <- {};
		groups[key][AIStation.GetStationID(t)] <- t;
	}
	return groups;
}

function SharingTestAI::ServeStops(key, stops)
{
	local pick = [];
	foreach (_, t in stops) { pick.append(t); if (pick.len() == 2) break; }
	local engine = this.PickEngine();
	if (engine == null) return false;
	local depot = this.BuildDepotNear(pick[0]);
	if (depot == null) return false;
	local first = null;
	for (local i = 0; i < BUSES_PER_LINE; i++) {
		local v = AIVehicle.BuildVehicle(depot, engine);
		if (!AIVehicle.IsValidVehicle(v)) break;
		if (first == null) {
			if (!AIOrder.AppendOrder(v, pick[0], AIOrder.OF_NON_STOP_INTERMEDIATE) ||
					!AIOrder.AppendOrder(v, pick[1], AIOrder.OF_NON_STOP_INTERMEDIATE)) {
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
	this.NameLine(first, this.Short(AITown.GetName(AITile.GetClosestTown(pick[0])), 20) + " Shared Shuttle");
	/* AIStation.GetName only names this company's stations, so name the town instead. */
	AILog.Info("Running " + BUSES_PER_LINE + " buses between two bus stops of company " + AITile.GetOwner(pick[0]) +
			" in " + AITown.GetName(AITile.GetClosestTown(pick[0])));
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

function SharingTestAI::Start()
{
	if (AICompany.GetName(AICompany.COMPANY_SELF).find("SharingTest") == null) {
		local i = 1;
		while (!AICompany.SetName("SharingTest #" + i)) i++;
	}
	foreach (rt, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_ROAD)) { AIRoad.SetCurrentRoadType(rt); break; }
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());

	/* When resumed from a savegame, count the lines already running. */
	foreach (v, _ in AIVehicleList()) {
		if (AIOrder.GetOrderCount(v) > 0) this.done[this.Key(AIOrder.GetOrderDestination(v, 0))] <- true;
	}

	while (true) {
		try {
			if (this.done.len() < MAX_LINES) {
				foreach (key, stops in this.ForeignStops()) {
					if (key in this.done || stops.len() < 2 || this.done.len() >= MAX_LINES) continue;
					if (this.ServeStops(key, stops)) this.done[key] <- true;
				}
			}
			this.KeepLinesGrouped();
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(74 * 5);
	}
}
