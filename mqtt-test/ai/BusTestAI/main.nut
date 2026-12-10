/*
 * BusTestAI: a deliberately small AI used to generate activity for MQTT testing.
 * For each served town it builds two drive-through bus stops on existing town
 * roads, a depot, and a few buses shuttling between the stops. It then keeps
 * adding towns while it can afford to, and adds buses to busy lines.
 */

class BusTestAI extends AIController {
	road_type = null;
	pax = null;
	engine = null;
	used_towns = null;
	lines = null; // array of { a = station tile, b = station tile, depot = tile, vehicles = [ids] }

	constructor() {
		this.used_towns = {};
		this.lines = [];
	}
}

/*
 * Make every station order of this company's vehicles non-stop, so vehicles only stop at the
 * stations in their orders. Games saved before the AI gave non-stop orders still hold stopping
 * orders, under which road vehicles and trains also stop at every station they pass, including
 * other companies' stations (paying infrastructure sharing fees there when sharing is enabled).
 */
function BusTestAI::MakeOrdersNonStop()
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

function BusTestAI::Start()
{
	/* Keep the existing name when resumed from a savegame. */
	if (AICompany.GetName(AICompany.COMPANY_SELF).find("BusTest") == null) {
		local i = 1;
		while (!AICompany.SetName("BusTest #" + i)) i++;
	}

	foreach (rt, _ in AIRoadTypeList(AIRoad.ROADTRAMTYPES_ROAD)) { this.road_type = rt; break; }
	AIRoad.SetCurrentRoadType(this.road_type);

	foreach (c, _ in AICargoList()) {
		if (AICargo.HasCargoClass(c, AICargo.CC_PASSENGERS)) { this.pax = c; break; }
	}

	this.MakeOrdersNonStop();
	AICompany.SetLoanAmount(AICompany.GetMaxLoanAmount());

	while (true) {
		try {
			this.engine = this.PickEngine();
			if (this.engine != null && this.lines.len() < 12 && AICompany.GetBankBalance(AICompany.COMPANY_SELF) > 15000) {
				this.ServeNewTown();
			}
			this.GrowLines();
		} catch (e) {
			AILog.Error("Loop error: " + e);
		}
		this.Sleep(74 * 3);
	}
}

function BusTestAI::PickEngine()
{
	local list = AIEngineList(AIVehicle.VT_ROAD);
	list.Valuate(AIEngine.IsBuildable);
	list.KeepValue(1);
	list.Valuate(AIEngine.HasPowerOnRoad, this.road_type);
	list.KeepValue(1);
	list.Valuate(AIEngine.GetCargoType);
	list.KeepValue(this.pax);
	list.Valuate(AIEngine.GetCapacity);
	list.Sort(AIList.SORT_BY_VALUE, AIList.SORT_DESCENDING);
	return list.IsEmpty() ? null : list.Begin();
}

/* Direction of a straight, non-junction road tile, as an offset, or null. */
function BusTestAI::StraightAxis(t)
{
	local dx = AIMap.GetTileIndex(1, 0);
	local dy = AIMap.GetTileIndex(0, 1);
	local x1 = AIRoad.AreRoadTilesConnected(t, t + dx), x2 = AIRoad.AreRoadTilesConnected(t, t - dx);
	local y1 = AIRoad.AreRoadTilesConnected(t, t + dy), y2 = AIRoad.AreRoadTilesConnected(t, t - dy);
	if (x1 && x2 && !y1 && !y2) return dx;
	if (y1 && y2 && !x1 && !x2) return dy;
	return null;
}

function BusTestAI::ServeNewTown()
{
	local towns = AITownList();
	towns.Valuate(AITown.GetPopulation);
	towns.KeepAboveValue(300);
	foreach (t, _ in this.used_towns) towns.RemoveItem(t);
	if (towns.IsEmpty()) {
		/* All towns tried: allow retrying the unserved ones. */
		this.used_towns = {};
		foreach (line in this.lines) this.used_towns[AITile.GetClosestTown(line.a)] <- true;
		return;
	}
	/* Random-ish choice so several instances spread over the map. */
	towns.Valuate(AIBase.RandItem);
	local town = towns.Begin();
	this.used_towns[town] <- true;

	local centre = AITown.GetLocation(town);
	local r = 10;
	local tiles = AITileList();
	tiles.AddRectangle(AIMap.GetTileIndex(max(1, AIMap.GetTileX(centre) - r), max(1, AIMap.GetTileY(centre) - r)),
			AIMap.GetTileIndex(min(AIMap.GetMapSizeX() - 2, AIMap.GetTileX(centre) + r), min(AIMap.GetMapSizeY() - 2, AIMap.GetTileY(centre) + r)));
	tiles.Valuate(AIRoad.IsRoadTile);
	tiles.KeepValue(1);
	tiles.Valuate(AITile.GetCargoAcceptance, this.pax, 1, 1, 3);
	tiles.KeepAboveValue(7);

	local candidates = [];
	foreach (t, _ in tiles) {
		local axis = this.StraightAxis(t);
		if (axis != null) candidates.append({ tile = t, axis = axis });
	}
	if (candidates.len() < 2) { AILog.Info(AITown.GetName(town) + ": no stop locations"); return; }

	local a = null, b = null;
	foreach (ca in candidates) {
		foreach (cb in candidates) {
			local d = AIMap.DistanceManhattan(ca.tile, cb.tile);
			if (d >= 7 && d <= 16) { a = ca; b = cb; break; }
		}
		if (a != null) break;
	}
	if (a == null) { AILog.Info(AITown.GetName(town) + ": no stop pair"); return; }

	if (!AIRoad.BuildDriveThroughRoadStation(a.tile, a.tile + a.axis, AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW)) {
		AILog.Warning(AITown.GetName(town) + ": stop failed: " + AIError.GetLastErrorString());
		return;
	}
	if (!AIRoad.BuildDriveThroughRoadStation(b.tile, b.tile + b.axis, AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW)) {
		AIRoad.RemoveRoadStation(a.tile);
		return;
	}

	local depot = this.BuildDepotNear(a.tile);
	if (depot == null) depot = this.BuildDepotNear(b.tile);
	if (depot == null) {
		AIRoad.RemoveRoadStation(a.tile);
		AIRoad.RemoveRoadStation(b.tile);
		AILog.Info(AITown.GetName(town) + ": no depot location");
		return;
	}

	/* Optionally a third stop, making a circular A-B-C line. */
	local c = null;
	foreach (cc in candidates) {
		if (AIMap.DistanceManhattan(cc.tile, b.tile) >= 6 && AIMap.DistanceManhattan(cc.tile, a.tile) >= 6) { c = cc; break; }
	}
	if (c != null && !AIRoad.BuildDriveThroughRoadStation(c.tile, c.tile + c.axis, AIRoad.ROADVEHTYPE_BUS, AIStation.STATION_NEW)) c = null;

	local line = { a = a.tile, b = b.tile, c = (c == null ? null : c.tile), depot = depot, vehicles = [] };
	this.lines.append(line);
	this.AddBus(line);
	this.AddBus(line);
	AILog.Info("Serving " + AITown.GetName(town) + " with " + line.vehicles.len() + " buses, " + (line.c == null ? 2 : 3) + " stops");
}

function BusTestAI::BuildDepotNear(stop)
{
	local offsets = [AIMap.GetTileIndex(1, 0), AIMap.GetTileIndex(-1, 0), AIMap.GetTileIndex(0, 1), AIMap.GetTileIndex(0, -1)];
	local roads = AITileList();
	roads.AddRectangle(stop - AIMap.GetTileIndex(6, 6), stop + AIMap.GetTileIndex(6, 6));
	roads.Valuate(AIRoad.IsRoadTile);
	roads.KeepValue(1);
	roads.Valuate(AIMap.DistanceManhattan, stop);
	roads.Sort(AIList.SORT_BY_VALUE, AIList.SORT_ASCENDING);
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

function BusTestAI::AddBus(line)
{
	local v = AIVehicle.BuildVehicle(line.depot, this.engine);
	if (!AIVehicle.IsValidVehicle(v)) return false;
	if (line.vehicles.len() == 0) {
		AIOrder.AppendOrder(v, line.a, AIOrder.OF_NON_STOP_INTERMEDIATE);
		AIOrder.AppendOrder(v, line.b, AIOrder.OF_NON_STOP_INTERMEDIATE);
		if (line.c != null) AIOrder.AppendOrder(v, line.c, AIOrder.OF_NON_STOP_INTERMEDIATE);
	} else {
		AIOrder.ShareOrders(v, line.vehicles[0]);
	}
	AIVehicle.StartStopVehicle(v);
	line.vehicles.append(v);
	return true;
}

function BusTestAI::GrowLines()
{
	foreach (line in this.lines) {
		if (line.vehicles.len() >= 5) continue;
		local waiting = AIStation.GetCargoWaiting(AIStation.GetStationID(line.a), this.pax) +
				AIStation.GetCargoWaiting(AIStation.GetStationID(line.b), this.pax);
		if (waiting > 60 && AICompany.GetBankBalance(AICompany.COMPANY_SELF) > 10000) this.AddBus(line);
	}
}
