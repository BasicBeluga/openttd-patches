/*
 * This file is part of OpenTTD.
 * OpenTTD is free software; you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, version 2.
 * OpenTTD is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
 * See the GNU General Public License for more details. You should have received a copy of the GNU General Public License along with OpenTTD. If not, see <https://www.gnu.org/licenses/old-licenses/gpl-2.0>.
 */

/** @file network_mqtt_game.cpp MQTT bridge: vehicle, route and fleet events built from game state. Read-only: never changes game state. */

#include "../stdafx.h"
#include "network_mqtt.h"
#include "../vehicle_base.h"
#include "../order_base.h"
#include "../group.h"
#include "../station_base.h"
#include "../strings_func.h"
#include "../date_func.h"
#include "../map_func.h"
#include "../cargotype.h"
#include "../settings_type.h"
#include "../linkgraph/linkgraph.h"
#include "../clear_map.h"
#include "../tree_map.h"
#include "../water_map.h"
#include "../rail_map.h"
#include "../rail_settings.h"
#include "../road_map.h"
#include "../station_map.h"
#include "../bridge_map.h"
#include "../tunnel_map.h"
#include "../tunnelbridge_map.h"
#include "../town_map.h"
#include "../town.h"
#include "../industry_map.h"
#include "../industry.h"
#include "../newgrf_airporttiles.h"
#include "../object_map.h"
#include "../object_base.h"
#include "../company_base.h"
#include "../house.h"
#include "../landscape.h"
#include "../console_func.h"
#include "../openttd.h"
#include "../3rdparty/nlohmann/json.hpp"

#include "table/strings.h"

#include <algorithm>
#include <map>
#include <set>
#include <tuple>
#include <vector>
#include <chrono>
#include <mutex>
#include <thread>
#include <unordered_map>

#if defined(WITH_ZLIB)
#	include <zlib.h>
#endif

#include "../safeguards.h"

static const char *MqttVehicleTypeName(VehicleType type)
{
	switch (type) {
		case VehicleType::Train: return "train";
		case VehicleType::Road: return "road";
		case VehicleType::Ship: return "ship";
		case VehicleType::Aircraft: return "aircraft";
		default: return "other";
	}
}

static std::string MqttEconDate()
{
	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	return fmt::format("{:04}-{:02}-{:02}", ymd.year.base(), ymd.month + 1, ymd.day);
}

static int64_t MqttRouteID(const Vehicle *v)
{
	return v->orders != nullptr ? static_cast<int64_t>(v->orders->index.base()) : -1;
}

/** Load of a whole consist in percent of its capacity, or -1 without capacity. */
static int MqttLoadPercent(const Vehicle *v)
{
	uint64_t cap = 0, count = 0;
	for (const Vehicle *u = v; u != nullptr; u = u->Next()) {
		cap += u->cargo_cap;
		count += u->cargo.StoredCount();
	}
	return cap == 0 ? -1 : static_cast<int>(count * 100 / cap);
}

static nlohmann::json MqttVehicleEvent(const Vehicle *v)
{
	return {
		{"v", v->index.base()},
		{"unit", v->unitnumber},
		{"company", v->owner.base()},
		{"type", MqttVehicleTypeName(v->type)},
		{"route", MqttRouteID(v)},
		{"order", v->cur_real_order_index},
		{"station", v->last_station_visited.base()},
		{"tick", _state_ticks.base()},
		{"date", MqttEconDate()},
		{"late", v->lateness_counter},
		{"tt", v->vehicle_flags.Test(VehicleFlag::TimetableStarted)},
	};
}

/** Revenue settled per vehicle since it arrived, reported with its departure. Bridge bookkeeping only. */
static std::unordered_map<uint32_t, int64_t> _mqtt_stop_income;

static void MqttPublishJson(std::string_view subtopic, const nlohmann::json &j)
{
	NetworkMqttPublish(subtopic, j.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace));
}

/**
 * Infrastructure sharing fees paid since the last fleet snapshot, as money fractions (shifted 8 bits to the left),
 * keyed by paying company, route (-1 without orders), infrastructure owner and station (-1 for track).
 * Bridge bookkeeping only: counts while the bridge is connected, reset with each fleet snapshot.
 */
static std::map<std::tuple<uint16_t, int64_t, uint16_t, int64_t>, int64_t> _mqtt_sharing_fees;

/**
 * A vehicle paid an infrastructure sharing fee to another company.
 * @param v The vehicle that paid.
 * @param infra_owner The company that owns the infrastructure.
 * @param station The station used, or StationID::Invalid() for track.
 * @param cost_fract Amount paid as money fraction (shifted 8 bits to the left).
 */
void NetworkMqttSharingFee(const Vehicle *v, uint16_t infra_owner, uint32_t station, int64_t cost_fract)
{
	if (!NetworkMqttIsActive()) return;
	const int64_t st = station == StationID::Invalid().base() ? -1 : static_cast<int64_t>(station);
	_mqtt_sharing_fees[{v->owner.base(), MqttRouteID(v), infra_owner, st}] += cost_fract;
}

/** Sharing fees paid since the last fleet snapshot, one entry per route, owner and station; then start a new period. */
static nlohmann::json MqttTakeSharingFees()
{
	nlohmann::json fees = nlohmann::json::array();
	for (const auto &[key, fract] : _mqtt_sharing_fees) {
		const auto &[payer, route, owner, station] = key;
		const int64_t paid = fract >> 8;
		if (paid == 0) continue;
		nlohmann::json e = {
			{"company", payer},
			{"route", route},
			{"owner", owner},
			{"station", station},
			{"paid", paid},
		};
		if (station >= 0 && Station::IsValidID(static_cast<StationID::BaseType>(station))) {
			e["station_name"] = GetString(STR_STATION_NAME, StationID(static_cast<StationID::BaseType>(station)));
		}
		fees.push_back(std::move(e));
	}
	_mqtt_sharing_fees.clear();
	return fees;
}

/** A vehicle starts loading at a station. */
void NetworkMqttVehicleArrived(const Vehicle *v)
{
	if (!NetworkMqttIsActive() || !NetworkMqttVehicleEventsEnabled()) return;
	_mqtt_stop_income.erase(v->index.base());
	MqttPublishJson("vehicle/arrive", MqttVehicleEvent(v));
}

/**
 * Revenue was settled for a vehicle unloading at a station.
 * @param v The front vehicle.
 * @param income Revenue including transfer credits.
 */
void NetworkMqttVehicleIncome(const Vehicle *v, int64_t income)
{
	if (!NetworkMqttIsActive() || !NetworkMqttVehicleEventsEnabled()) return;
	_mqtt_stop_income[v->index.base()] += income;
}

/** A vehicle leaves a station; reports the revenue settled during this stop. */
void NetworkMqttVehicleDeparting(const Vehicle *v)
{
	if (!NetworkMqttIsActive() || !NetworkMqttVehicleEventsEnabled()) return;
	nlohmann::json j = MqttVehicleEvent(v);
	int64_t income = 0;
	auto it = _mqtt_stop_income.find(v->index.base());
	if (it != _mqtt_stop_income.end()) {
		income = it->second;
		_mqtt_stop_income.erase(it);
	}
	j["income"] = income;
	j["load"] = MqttLoadPercent(v);
	MqttPublishJson("vehicle/depart", j);
}

/** Publish every primary vehicle's profitability and every route (shared order list) with its stops. */
void NetworkMqttPublishFleet()
{
	if (!NetworkMqttIsActive()) return;

	nlohmann::json vehicles = nlohmann::json::array();
	std::set<const OrderList *> routes_seen;
	for (const Vehicle *v : Vehicle::Iterate()) {
		if (!v->IsPrimaryVehicle()) continue;
		vehicles.push_back({
			{"v", v->index.base()},
			{"unit", v->unitnumber},
			{"company", v->owner.base()},
			{"type", MqttVehicleTypeName(v->type)},
			{"name", GetString(STR_VEHICLE_NAME, v->index)},
			{"route", MqttRouteID(v)},
			{"group", Group::IsValidID(v->group_id) ? static_cast<int64_t>(v->group_id.base()) : -1},
			{"profit_this_year", static_cast<int64_t>(v->GetDisplayProfitThisYear())},
			{"profit_last_year", static_cast<int64_t>(v->GetDisplayProfitLastYear())},
			{"profit_lifetime", static_cast<int64_t>(v->GetDisplayProfitLifetime())}, // JGRPP
			{"value", static_cast<int64_t>(v->value)},
			{"age_days", v->age.base()},
			{"reliability", v->reliability * 100 / 0x10000},
			{"late", v->lateness_counter},
			{"timetable", {
				{"started", v->vehicle_flags.Test(VehicleFlag::TimetableStarted)},
				{"start_tick", v->timetable_start.base()},
				{"autofill", v->vehicle_flags.Test(VehicleFlag::AutofillTimetable)},
				{"automate", v->vehicle_flags.Test(VehicleFlag::AutomateTimetable)}, // JGRPP
				{"separation", v->vehicle_flags.Test(VehicleFlag::TimetableSeparation)}, // JGRPP
				{"scheduled_dispatch", v->vehicle_flags.Test(VehicleFlag::ScheduledDispatch)}, // JGRPP
			}},
		});
		if (v->orders != nullptr) routes_seen.insert(v->orders);
	}

	nlohmann::json routes = nlohmann::json::array();
	for (const OrderList *ol : routes_seen) {
		nlohmann::json stops = nlohmann::json::array();
		for (VehicleOrderID i = 0; i < ol->GetNumOrders(); i++) {
			const Order *o = ol->GetOrderAt(i);
			if (o == nullptr || !o->IsType(OT_GOTO_STATION)) continue;
			StationID sid = o->GetDestination().ToStationID();
			const Station *st = Station::GetIfValid(sid);
			if (st == nullptr) continue;
			stops.push_back({
				{"order", i},
				{"station", sid.base()},
				{"name", GetString(STR_STATION_NAME, sid)},
				{"x", TileX(st->xy)},
				{"y", TileY(st->xy)},
				/* JGRPP order occupancy: average load on departure for this order, 0..100, or -1 if unknown. */
				{"occupancy", o->GetOccupancy() == 0 ? -1 : o->GetOccupancy() - 1},
				/* Timetable in ticks: travel to this stop from the previous order, and wait here; -1 when not timetabled. */
				{"travel", o->IsTravelTimetabled() ? static_cast<int64_t>(o->GetTravelTime()) : -1},
				{"wait", o->IsWaitTimetabled() ? static_cast<int64_t>(o->GetWaitTime()) : -1},
				{"dispatch", o->GetDispatchScheduleIndex()}, // JGRPP scheduled dispatch schedule index, -1 if none
			});
		}
		/* JGRPP scheduled dispatch: departure slots repeat every 'duration' ticks from 'start_tick'. */
		nlohmann::json schedules = nlohmann::json::array();
		for (uint i = 0; i < ol->GetScheduledDispatchScheduleCount(); i++) {
			const DispatchSchedule &ds = ol->GetDispatchScheduleByIndex(i);
			if (!ds.IsScheduledDispatchValid()) continue;
			nlohmann::json slots = nlohmann::json::array();
			for (const DispatchSlot &slot : ds.GetScheduledDispatch()) slots.push_back(slot.offset);
			schedules.push_back({
				{"index", i},
				{"name", ds.ScheduleName()},
				{"start_tick", ds.GetScheduledDispatchStartTick().base()},
				{"duration", ds.GetScheduledDispatchDuration()},
				{"max_delay", ds.GetScheduledDispatchDelay()},
				{"slots", std::move(slots)},
			});
		}

		const Vehicle *first = ol->GetFirstSharedVehicle();
		/* The route's line name: the name of the group its vehicles are in, when they share one that has a name. */
		const Group *g = first != nullptr ? Group::GetIfValid(first->group_id) : nullptr;
		if (g != nullptr) {
			for (const Vehicle *u = first; u != nullptr; u = u->NextShared()) {
				if (u->group_id != g->index) { g = nullptr; break; }
			}
		}
		routes.push_back({
			{"route", ol->index.base()},
			{"company", first != nullptr ? first->owner.base() : 0},
			{"name", g != nullptr && !g->name.empty() ? nlohmann::json(g->name) : nlohmann::json(nullptr)},
			{"group", g != nullptr ? static_cast<int64_t>(g->index.base()) : -1},
			{"vehicles", ol->GetNumVehicles()},
			{"timetable_complete", ol->IsCompleteTimetable()},
			{"timetable_duration", static_cast<int64_t>(ol->GetTimetableDurationIncomplete())},
			{"stops", std::move(stops)},
			{"dispatch_schedules", std::move(schedules)},
		});
	}

	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	MqttPublishJson("fleet/monthly", {
		{"year", ymd.year.base()},
		{"month", ymd.month + 1},
		{"date", MqttEconDate()},
		{"tick", _state_ticks.base()},
		{"ticks_per_day", DAY_TICKS * DayLengthFactor()}, // JGRPP day length factor
		{"day_length_factor", DayLengthFactor()},
		{"vehicles", std::move(vehicles)},
		{"routes", std::move(routes)},
		/* Infrastructure sharing fees paid since the previous fleet snapshot (or since the bridge connected). */
		{"sharing_fees", MqttTakeSharingFees()},
	});
}

/**
 * Planned flows through a station, per origin station: how the flow from that origin splits over next hops.
 * A next hop equal to the station itself means the cargo is delivered here.
 * @return [{"origin": id, "via": [[next hop, flow], ...]}, ...]
 */
static nlohmann::json MqttStationFlows(const GoodsEntry &ge)
{
	nlohmann::json flows = nlohmann::json::array();
	if (ge.data == nullptr) return flows;
	for (const FlowStat &fs : ge.data->flows) {
		nlohmann::json via = nlohmann::json::array();
		uint32_t prev = 0;
		for (const FlowStat::ShareEntry &e : fs) {
			const uint32_t cumulative = e.first;
			if (cumulative > prev) via.push_back({e.second.base(), cumulative - prev});
			prev = cumulative;
		}
		if (!via.empty()) flows.push_back({{"origin", fs.GetOrigin().base()}, {"via", std::move(via)}});
	}
	return flows;
}

/**
 * Publish the cargodist link graph of every cargo that has one: per station its supply and acceptance from the
 * link graph, waiting cargo, rating and planned flow; per link its capacity, usage and planned flow (all scaled
 * to a month, as in the link graph overlay), travel time and the cargo waiting at the origin to go via it.
 * Topic: out/cargo/monthly.
 */
void NetworkMqttPublishCargo()
{
	if (!NetworkMqttIsActive()) return;

	nlohmann::json cargos = nlohmann::json::array();
	for (const CargoSpec *cs : CargoSpec::Iterate()) {
		const CargoType c = cs->Index();
		nlohmann::json stations = nlohmann::json::array();
		nlohmann::json links = nlohmann::json::array();
		for (const Station *st : Station::Iterate()) {
			const GoodsEntry &ge = st->goods[c];
			if (!LinkGraph::IsValidID(ge.link_graph)) continue;
			const LinkGraph &lg = *LinkGraph::Get(ge.link_graph);
			if (ge.node >= lg.Size()) continue;
			const auto node = lg[ge.node];
			stations.push_back({
				{"station", st->index.base()},
				{"name", GetString(STR_STATION_NAME, st->index)},
				{"owner", st->owner.base()},
				{"x", TileX(st->xy)},
				{"y", TileY(st->xy)},
				{"link_graph", ge.link_graph.base()},
				{"supply", lg.Monthly(node.Supply())},
				{"acceptance", node.Demand()},
				{"waiting", ge.CargoAvailableCount()},
				{"reserved", ge.CargoReservedCount()},
				{"rating", ge.HasRating() ? ge.rating * 100 / 255 : -1},
				{"planned", ge.data != nullptr ? ge.data->flows.GetFlow() : 0},
				{"flows", MqttStationFlows(ge)},
			});
			lg.IterateEdgesFromNode(ge.node, [&](NodeID, NodeID to_id, LinkGraph::ConstEdge edge) {
				if (edge.Capacity() == 0) return;
				const StationID to = lg[to_id].Station();
				if (!Station::IsValidID(to)) return;
				links.push_back({
					{"from", st->index.base()},
					{"to", to.base()},
					{"capacity", lg.Monthly(edge.Capacity())},
					{"usage", lg.Monthly(edge.Usage())},
					{"planned", ge.data != nullptr ? ge.data->flows.GetFlowVia(to) : 0},
					{"waiting", ge.CargoAvailableViaCount(to)},
					{"travel_time", edge.TravelTime()},
				});
			});
		}
		if (stations.empty()) continue;
		const char *dist = "other";
		switch (_settings_game.linkgraph.GetDistributionType(c)) {
			case DistributionType::Manual: dist = "manual"; break;
			case DistributionType::Asymmetric: dist = "asymmetric"; break;
			case DistributionType::Symmetric: dist = "symmetric"; break;
			case DistributionType::AsymmetricEqual: dist = "asymmetric_equal"; break; // JGRPP
			case DistributionType::AsymmetricNearest: dist = "asymmetric_nearest"; break; // JGRPP
			default: break;
		}
		cargos.push_back({
			{"cargo", c},
			{"label", std::string(reinterpret_cast<const char *>(&cs->label), 4)},
			{"name", GetString(cs->name)},
			{"distribution", dist},
			{"stations", std::move(stations)},
			{"links", std::move(links)},
		});
	}
	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	MqttPublishJson("cargo/monthly", {
		{"year", ymd.year.base()},
		{"month", ymd.month + 1},
		{"date", MqttEconDate()},
		{"tick", _state_ticks.base()},
		{"ticks_per_day", DAY_TICKS * DayLengthFactor()},
		{"cargos", std::move(cargos)},
	});
}

/* ---------- world map ---------- */

/** Tile classes in the map/tiles snapshot. Documented in docs/mqtt.md; keep the two in step. */
enum MqttTileClass : uint8_t {
	MTC_VOID = 0, MTC_GRASS, MTC_ROUGH, MTC_ROCKS, MTC_FIELDS, MTC_SNOW, MTC_DESERT, MTC_TREES,
	MTC_SEA, MTC_COAST, MTC_RIVER, MTC_CANAL, MTC_LOCK, MTC_SHIP_DEPOT,
	MTC_HOUSE, MTC_INDUSTRY, MTC_RAIL, MTC_RAIL_DEPOT, MTC_ROAD, MTC_CROSSING, MTC_ROAD_DEPOT,
	MTC_STATION, MTC_TUNNEL, MTC_BRIDGE_HEAD, MTC_OBJECT,
};

static std::thread _mqtt_map_thread; ///< Compresses and sends a map snapshot.
static std::mutex _mqtt_map_report_mutex;
static std::string _mqtt_map_report; ///< Result of the last snapshot, printed on the game thread.

static std::string MqttBase64(const uint8_t *data, size_t len)
{
	static const char table[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
	std::string out;
	out.reserve((len + 2) / 3 * 4);
	for (size_t i = 0; i < len; i += 3) {
		uint32_t n = data[i] << 16;
		if (i + 1 < len) n |= data[i + 1] << 8;
		if (i + 2 < len) n |= data[i + 2];
		out += table[(n >> 18) & 63];
		out += table[(n >> 12) & 63];
		out += i + 1 < len ? table[(n >> 6) & 63] : '=';
		out += i + 2 < len ? table[n & 63] : '=';
	}
	return out;
}

/** Class, detail and extra bytes of one tile; the height is stored separately. */
static void MqttClassifyTile(TileIndex t, uint8_t &cls, uint8_t &detail, uint8_t &extra)
{
	cls = MTC_VOID;
	detail = 0;
	extra = 0;
	auto owner = [&]() { return static_cast<uint8_t>(GetTileOwner(t).base()); };
	switch (GetTileType(t)) {
		case TileType::Clear:
			if (IsSnowTile(t)) {
				cls = MTC_SNOW;
			} else {
				switch (GetClearGround(t)) {
					case ClearGround::Rough: cls = MTC_ROUGH; break;
					case ClearGround::Rocks: cls = MTC_ROCKS; break;
					case ClearGround::Fields: cls = MTC_FIELDS; extra = static_cast<uint8_t>(GetFieldType(t)); break;
					case ClearGround::Desert: cls = MTC_DESERT; break;
					default: cls = MTC_GRASS; break;
				}
			}
			detail = static_cast<uint8_t>(GetClearDensity(t));
			break;
		case TileType::Trees:
			cls = MTC_TREES;
			detail = static_cast<uint8_t>(GetTreeCount(t) | (to_underlying(GetTreeGround(t)) << 4));
			extra = static_cast<uint8_t>(GetTreeType(t));
			break;
		case TileType::Water:
			/* Ship depots carry their axis (bit 0) and part (bit 1), locks their part (bits 0-1: middle, lower,
			 * upper) and direction (bits 2-3), so the 3D view can pick a model. */
			if (IsShipDepot(t)) {
				cls = MTC_SHIP_DEPOT;
				detail = static_cast<uint8_t>(to_underlying(GetShipDepotAxis(t)) | (to_underlying(GetShipDepotPart(t)) << 1));
			} else if (IsLock(t)) {
				cls = MTC_LOCK;
				detail = static_cast<uint8_t>(to_underlying(GetLockPart(t)) | (to_underlying(GetLockDirection(t)) << 2));
			} else if (IsCoast(t)) {
				cls = MTC_COAST;
			} else if (IsRiver(t)) {
				cls = MTC_RIVER;
			} else if (IsCanal(t)) {
				cls = MTC_CANAL;
			} else {
				cls = MTC_SEA;
			}
			extra = owner();
			break;
		case TileType::Railway:
			if (IsRailDepot(t)) {
				cls = MTC_RAIL_DEPOT;
				detail = static_cast<uint8_t>(GetRailDepotDirection(t));
			} else {
				cls = MTC_RAIL;
				detail = static_cast<uint8_t>(GetTrackBits(t)) | (HasSignals(t) ? 0x40 : 0);
			}
			extra = owner();
			/* Which of the tile's four signals are present, over the owner (always a company, below 16). */
			if (cls == MTC_RAIL && HasSignals(t)) extra = static_cast<uint8_t>((extra & 15) | (GetPresentSignals(t) << 4));
			break;
		case TileType::Road:
			if (IsRoadDepot(t)) {
				cls = MTC_ROAD_DEPOT;
				detail = static_cast<uint8_t>(GetRoadDepotDirection(t));
			} else if (IsLevelCrossing(t)) {
				cls = MTC_CROSSING;
				detail = static_cast<uint8_t>(GetCrossingRoadAxis(t));
			} else {
				cls = MTC_ROAD;
				detail = static_cast<uint8_t>(GetRoadBits(t, RoadTramType::Road).base() | (GetRoadBits(t, RoadTramType::Tram).base() << 4));
			}
			extra = owner();
			break;
		case TileType::House: {
			cls = MTC_HOUSE;
			HouseID id = GetHouseType(t);
			/* A NewGRF house as the original house it substitutes, which the 3D view has a model of. */
			const HouseID shown = id >= NEW_HOUSE_OFFSET ? HouseSpec::Get(id)->grf_prop.subst_id : id;
			extra = static_cast<uint8_t>(shown < NEW_HOUSE_OFFSET ? shown : 0);
			/* The population of a multi-tile house is on its northern part; share it over the parts. */
			HouseID north = id;
			GetHouseNorthPart(north);
			const HouseSpec *hs = HouseSpec::Get(north);
			uint parts = hs->building_flags.Test(BuildingFlag::Size2x2) ? 4 : (hs->building_flags.Any({BuildingFlag::Size2x1, BuildingFlag::Size1x2}) ? 2 : 1);
			detail = static_cast<uint8_t>(std::min<uint>(255, hs->population / parts));
			break;
		}
		case TileType::Station: {
			cls = MTC_STATION;
			/* Type in the low nibble, the tile graphics (layout) in the high one, so the 3D view can pick a model.
			 * A NewGRF rail station or waypoint layout counts as the plain platform of its axis. Airport tiles have
			 * more graphics than fit: their high four bits go in the high nibble of "extra", over the owner, which
			 * for an airport is a company (below 16) or, once its company has gone, none: sent as 15. A NewGRF
			 * airport tile counts as its substitute. */
			const StationType type = GetStationType(t);
			uint gfx = GetStationGfx(t);
			extra = owner();
			if (type == StationType::Airport) {
				if (gfx >= NEW_AIRPORTTILE_OFFSET) gfx = AirportTileSpec::Get(gfx)->grf_prop.subst_id;
				if (gfx >= NEW_AIRPORTTILE_OFFSET) gfx = 0;
				extra = static_cast<uint8_t>(std::min<uint>(extra, 15) | ((gfx >> 4) << 4));
				gfx &= 15;
			}
			if ((type == StationType::Rail || type == StationType::RailWaypoint) && gfx >= 8) gfx &= 1;
			if (gfx > 15) gfx = 0;
			detail = static_cast<uint8_t>(to_underlying(type) | (gfx << 4));
			break;
		}
		case TileType::Industry: {
			cls = MTC_INDUSTRY;
			detail = static_cast<uint8_t>(GetIndustryType(t));
			/* The original tile graphics drawn here (for a NewGRF tile, the original tile it substitutes), so the
			 * 3D view can pick a model; 255 for none. */
			IndustryGfx gfx = GetIndustryGfx(t);
			if (gfx >= NEW_INDUSTRYTILEOFFSET) gfx = GetIndustryTileSpec(gfx)->grf_prop.subst_id;
			extra = gfx < NEW_INDUSTRYTILEOFFSET ? static_cast<uint8_t>(gfx) : 255;
			break;
		}
		case TileType::TunnelBridge:
			cls = IsTunnel(t) ? MTC_TUNNEL : MTC_BRIDGE_HEAD;
			detail = static_cast<uint8_t>(to_underlying(GetTunnelBridgeTransportType(t)) | (to_underlying(GetTunnelBridgeDirection(t)) << 2));
			extra = owner();
			break;
		case TileType::Object:
			cls = MTC_OBJECT;
			detail = static_cast<uint8_t>(GetObjectType(t));
			extra = owner();
			/* A headquarters' owner is always a company: its size (0-4) goes in the high bits. */
			if (GetObjectType(t) == OBJECT_HQ) extra |= Object::GetByTile(t)->view << 4;
			break;
		default:
			break;
	}
}

/**
 * Publish the whole map: per tile its height, class, detail and extra byte (four planes of Map::Size() bytes,
 * tiles in index order, x fastest), deflated with zlib when available and base64 encoded, plus the towns,
 * industries, companies and bridges for labels and 3D drawing. Retained, so a viewer that connects later gets it.
 * Topic: out/map/tiles.
 */
void NetworkMqttPublishMap()
{
	if (!NetworkMqttIsActive()) return;

	const auto started = std::chrono::steady_clock::now();
	const size_t size = Map::Size();
	std::vector<uint8_t> planes(size * 4);
	nlohmann::json bridges = nlohmann::json::array();
	std::vector<uint32_t> signals; // tile index, then its signals' states, types and variants, per rail tile with signals
	for (TileIndex t(0); t < Map::Size(); ++t) {
		const size_t i = t.base();
		planes[i] = static_cast<uint8_t>(std::min<uint>(255, TileHeight(t)));
		MqttClassifyTile(t, planes[size + i], planes[2 * size + i], planes[3 * size + i]);
		if (IsPlainRailTile(t) && HasSignals(t)) {
			/* The track that uses present bits 2-3 (X, Y, upper or left), then the one that uses bits 0-1 (lower or right). */
			auto kind = [t](Track track) { return to_underlying(GetSignalType(t, track)) | (to_underlying(GetSignalVariant(t, track)) << 3); };
			signals.push_back(static_cast<uint32_t>(i));
			signals.push_back(GetSignalStates(t) | (kind(TRACK_UPPER) << 4) | (kind(TRACK_LOWER) << 8));
		}
		if (IsBridgeTile(t)) {
			TileIndex other = GetOtherBridgeEnd(t);
			if (other > t) {
				bridges.push_back({
					{"x1", TileX(t)}, {"y1", TileY(t)}, {"x2", TileX(other)}, {"y2", TileY(other)},
					{"z", GetBridgeHeight(t)},
					{"transport", to_underlying(GetTunnelBridgeTransportType(t))},
					{"type", GetTunnelBridgeTransportType(t) == TransportType::Water ? 0 : GetBridgeType(t)},
					{"owner", GetTileOwner(t).base()},
				});
			}
		}
	}

	nlohmann::json towns = nlohmann::json::array();
	for (const Town *town : Town::Iterate()) {
		towns.push_back({
			{"town", town->index.base()}, {"name", GetString(STR_TOWN_NAME, town->index)},
			{"x", TileX(town->xy)}, {"y", TileY(town->xy)}, {"population", town->cache.population},
		});
	}
	nlohmann::json industries = nlohmann::json::array();
	nlohmann::json industry_types = nlohmann::json::object();
	for (const Industry *ind : Industry::Iterate()) {
		industries.push_back({
			{"industry", ind->index.base()}, {"type", ind->type}, {"name", GetString(STR_INDUSTRY_NAME, ind->index)},
			{"x", TileX(ind->location.tile)}, {"y", TileY(ind->location.tile)}, {"w", ind->location.w}, {"h", ind->location.h},
		});
		industry_types[std::to_string(ind->type)] = GetString(GetIndustrySpec(ind->type)->name);
	}
	nlohmann::json companies = nlohmann::json::array();
	for (const Company *c : Company::Iterate()) {
		companies.push_back({{"company", c->index.base()}, {"name", GetString(STR_COMPANY_NAME, c->index)}, {"colour", to_underlying(c->colour)}});
	}

	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	nlohmann::json j = {
		{"date", MqttEconDate()},
		{"year", ymd.year.base()},
		{"tick", _state_ticks.base()},
		{"size_x", Map::SizeX()},
		{"size_y", Map::SizeY()},
		{"landscape", to_underlying(_settings_game.game_creation.landscape)},
		{"snow_line", _settings_game.game_creation.landscape == LandscapeType::Arctic ? GetSnowLine() : -1},
		{"planes", {"height", "class", "detail", "extra"}},
		{"industry_gfx", true}, // industry tiles carry their tile graphics in "extra"
		{"station_gfx", true}, // station tiles carry their tile graphics in the high nibble of "detail"
		{"rail_signals", true}, // rail tiles with signals carry which are present in the high nibble of "extra"
		{"signal_side_right", IsTrainSignalSideRight()},
		{"water_gfx", true}, // ship depot and lock tiles carry their part and direction in "detail"
		{"hq_size", true}, // headquarters tiles carry the size in the high bits of "extra"
		{"airport_gfx", true}, // airport tiles carry the high four bits of theirs in the high nibble of "extra"
		{"towns", std::move(towns)},
		{"industries", std::move(industries)},
		{"industry_types", std::move(industry_types)},
		{"companies", std::move(companies)},
		{"bridges", std::move(bridges)},
		/* Per rail tile with signals: its index, then a number with the green signals (bits 0-3, as present bits in
		 * "extra"), and the type (bits 0-2) and variant (bit 3, semaphore) of the signals on the track using
		 * present bits 2-3 (bits 4-7) and of those on the track using bits 0-1 (bits 8-11). */
		{"signal_data", std::move(signals)},
	};
	const auto game_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - started).count();

	/* Compressing a big map takes seconds: do that, and sending, off the game thread. Only one at a time. */
	NetworkMqttWaitForMap();
	_mqtt_map_thread = std::thread([planes = std::move(planes), j = std::move(j), game_ms, started]() mutable {
		std::string encoding = "base64";
		std::string data;
#if defined(WITH_ZLIB)
		uLongf packed_len = compressBound(static_cast<uLong>(planes.size()));
		std::vector<uint8_t> packed(packed_len);
		if (compress2(packed.data(), &packed_len, planes.data(), static_cast<uLong>(planes.size()), 6) == Z_OK) {
			data = MqttBase64(packed.data(), packed_len);
			encoding = "deflate+base64";
		}
#endif
		if (data.empty()) data = MqttBase64(planes.data(), planes.size());
		planes = {};
		j["encoding"] = encoding;
		j["data"] = std::move(data);
		const std::string payload = j.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
		NetworkMqttPublish("map/tiles", payload, true);
		const auto total_ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - started).count();
		std::lock_guard<std::mutex> lock(_mqtt_map_report_mutex);
		_mqtt_map_report = fmt::format("MQTT: published the map, {} kB: {} ms on the game thread, {} ms in all.", payload.size() / 1024, game_ms, total_ms);
	});
}

/** Wait for a map snapshot still being compressed or sent. Called before disconnecting. */
void NetworkMqttWaitForMap()
{
	if (_mqtt_map_thread.joinable()) _mqtt_map_thread.join();
}

/** Print the result of the last map snapshot, on the game thread. */
void NetworkMqttMapReport()
{
	std::string report;
	{
		std::lock_guard<std::mutex> lock(_mqtt_map_report_mutex);
		report.swap(_mqtt_map_report);
	}
	if (!report.empty()) IConsolePrint(CC_INFO, "{}", report);
}

static std::string MqttCargoLabel(CargoType c)
{
	const CargoSpec *cs = CargoSpec::Get(c);
	return std::string(reinterpret_cast<const char *>(&cs->label), 4);
}

/**
 * Publish every industry with what it produced, how much of that was transported and what it was delivered in the
 * last complete month, plus the stations that serve it, and per cargo the totals over the map.
 * Production chains (which industry types accept what others produce) can be read from `types`.
 * Topic: out/industry/monthly.
 */
void NetworkMqttPublishIndustries()
{
	if (!NetworkMqttIsActive()) return;

	struct CargoTotals { uint64_t produced = 0, transported = 0, delivered = 0; uint32_t producers = 0, served = 0, acceptors = 0, supplied = 0; };
	std::map<CargoType, CargoTotals> totals;
	struct TypeInfo { uint32_t count = 0; std::set<CargoType> produces, accepts; };
	std::map<IndustryType, TypeInfo> types;

	nlohmann::json industries = nlohmann::json::array();
	for (const Industry *ind : Industry::Iterate()) {
		TypeInfo &ti = types[ind->type];
		ti.count++;

		std::set<StationID> served_by;
		nlohmann::json produced = nlohmann::json::array();
		for (const auto &p : ind->Produced()) {
			if (!IsValidCargoType(p.cargo)) continue;
			ti.produces.insert(p.cargo);
			const auto &h = p.history[LAST_MONTH];
			for (const Station *st : ind->stations_near) {
				if (st->goods[p.cargo].HasRating()) served_by.insert(st->index);
			}
			produced.push_back({
				{"cargo", p.cargo},
				{"label", MqttCargoLabel(p.cargo)},
				{"production", h.production},
				{"transported", h.transported},
				{"waiting", p.waiting},
				{"rate", p.rate},
			});
			CargoTotals &t = totals[p.cargo];
			t.produced += h.production;
			t.transported += h.transported;
			t.producers++;
			if (h.transported > 0) t.served++;
		}
		nlohmann::json accepted = nlohmann::json::array();
		for (const auto &a : ind->Accepted()) {
			if (!IsValidCargoType(a.cargo)) continue;
			ti.accepts.insert(a.cargo);
			const uint32_t delivered = a.history != nullptr ? (*a.history)[LAST_MONTH].accepted : 0;
			accepted.push_back({
				{"cargo", a.cargo},
				{"label", MqttCargoLabel(a.cargo)},
				{"delivered", delivered},
				{"waiting", a.waiting},
				{"last_accepted", a.last_accepted.base()},
			});
			CargoTotals &t = totals[a.cargo];
			t.delivered += delivered;
			t.acceptors++;
			if (delivered > 0) t.supplied++;
		}
		nlohmann::json stations = nlohmann::json::array();
		for (StationID sid : served_by) stations.push_back(sid.base());

		industries.push_back({
			{"industry", ind->index.base()},
			{"type", ind->type},
			{"name", GetString(STR_INDUSTRY_NAME, ind->index)},
			{"x", TileX(ind->location.tile)},
			{"y", TileY(ind->location.tile)},
			{"town", ind->town != nullptr ? (int)ind->town->index.base() : -1},
			{"prod_level", ind->prod_level},
			{"produced", std::move(produced)},
			{"accepted", std::move(accepted)},
			{"served_by", std::move(stations)},
		});
	}

	nlohmann::json type_list = nlohmann::json::array();
	for (const auto &[type, ti] : types) {
		nlohmann::json produces = nlohmann::json::array(), accepts = nlohmann::json::array();
		for (CargoType c : ti.produces) produces.push_back(MqttCargoLabel(c));
		for (CargoType c : ti.accepts) accepts.push_back(MqttCargoLabel(c));
		type_list.push_back({
			{"type", type},
			{"name", GetString(GetIndustrySpec(type)->name)},
			{"count", ti.count},
			{"produces", std::move(produces)},
			{"accepts", std::move(accepts)},
		});
	}

	nlohmann::json cargo_list = nlohmann::json::array();
	for (const auto &[c, t] : totals) {
		cargo_list.push_back({
			{"cargo", c},
			{"label", MqttCargoLabel(c)},
			{"name", GetString(CargoSpec::Get(c)->name)},
			{"produced", t.produced},
			{"transported", t.transported},
			{"delivered", t.delivered},
			{"producers", t.producers},
			{"producers_served", t.served},
			{"acceptors", t.acceptors},
			{"acceptors_supplied", t.supplied},
		});
	}

	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	MqttPublishJson("industry/monthly", {
		{"year", ymd.year.base()},
		{"month", ymd.month + 1},
		{"date", MqttEconDate()},
		{"tick", _state_ticks.base()},
		{"types", std::move(type_list)},
		{"cargos", std::move(cargo_list)},
		{"industries", std::move(industries)},
	});
}

/* ---------- vehicle heatmap ---------- */

/** Sampling interval of the heatmap in ticks; 0 is off, MQTT_HEATMAP_DAILY one sample per (JGRPP day length scaled) day. */
static uint32_t _mqtt_heatmap_interval = MQTT_HEATMAP_DAILY;

/** Heatmap counters since the last publish. Bridge bookkeeping only; never part of game state. */
struct MqttHeatmap {
	std::unordered_map<uint64_t, uint32_t> counts; ///< Key: tile << 16 | company << 8 | kind; value: samples.
	uint32_t samples = 0;         ///< Sampling passes so far.
	uint64_t sample_us = 0;       ///< Time spent sampling, in microseconds.
	uint64_t from_tick = 0;       ///< State tick of the first pass after the last reset.
	std::string from_date;        ///< Economy date of that pass.
	size_t map_size = 0;          ///< Map size the counters belong to; a different map resets them.
	uint64_t last_tick = 0;       ///< Last state tick sampled; going back means another game was loaded.

	void Reset()
	{
		this->counts.clear();
		this->samples = 0;
		this->sample_us = 0;
		this->from_date.clear();
	}
};
static MqttHeatmap _mqtt_heatmap;

/** Heatmap vehicle states, bits 2-3 of the kind byte; bits 0-1 hold the vehicle type. */
enum MqttHeatState : uint8_t { MHS_MOVING = 0, MHS_WAITING = 1, MHS_LOADING = 2 };

void NetworkMqttSetHeatmapInterval(uint32_t ticks)
{
	_mqtt_heatmap_interval = ticks;
	_mqtt_heatmap.Reset();
}

uint32_t NetworkMqttHeatmapInterval()
{
	return _mqtt_heatmap_interval;
}

/** The sampling interval in ticks now: a day is longer with a JGRPP day length factor. */
static uint32_t MqttHeatmapTicks()
{
	if (_mqtt_heatmap_interval == MQTT_HEATMAP_DAILY) return DAY_TICKS * DayLengthFactor();
	return _mqtt_heatmap_interval;
}

/**
 * Count every front vehicle on its tile, by owner, vehicle type and state: loading at a station, waiting
 * (standing still otherwise: at a red signal, queuing for a road stop, broken down) or moving.
 * Vehicles in a depot, stopped by their owner or crashed are left out. Called every game tick.
 */
void NetworkMqttTick()
{
	if (_mqtt_heatmap_interval == 0 || !NetworkMqttIsActive() || _game_mode != GameMode::Normal) return;
	const uint64_t tick = _state_ticks.base();
	const uint32_t interval = MqttHeatmapTicks();
	if (interval == 0 || tick % interval != 0) return;

	const auto started = std::chrono::steady_clock::now();
	MqttHeatmap &hm = _mqtt_heatmap;
	if (hm.map_size != Map::Size() || tick < hm.last_tick) {
		hm.Reset();
		hm.map_size = Map::Size();
	}
	hm.last_tick = tick;
	if (hm.samples == 0) {
		hm.from_tick = tick;
		hm.from_date = MqttEconDate();
	}

	for (const Vehicle *v : Vehicle::Iterate()) {
		if (!v->IsPrimaryVehicle()) continue;
		if (v->vehstatus.Any({VehState::Stopped, VehState::Crashed}) || v->IsInDepot()) continue;
		uint8_t type;
		switch (v->type) {
			case VehicleType::Train: type = 0; break;
			case VehicleType::Road: type = 1; break;
			case VehicleType::Ship: type = 2; break;
			case VehicleType::Aircraft: type = 3; break;
			default: continue;
		}
		if (v->tile >= Map::Size()) continue;
		uint8_t state = MHS_MOVING;
		if (v->current_order.IsType(OT_LOADING)) {
			state = MHS_LOADING;
		} else if (v->cur_speed == 0) {
			state = MHS_WAITING;
		}
		const uint64_t key = (static_cast<uint64_t>(v->tile.base()) << 16) | (static_cast<uint64_t>(v->owner.base() & 0xFF) << 8) | (type | (state << 2));
		hm.counts[key]++;
	}
	hm.samples++;
	hm.sample_us += std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - started).count();
}

/**
 * Publish the heatmap counted since the last publish, then start counting again.
 * Entries are sorted by tile and packed in four columns (tile uint32, company uint8, kind uint8, count uint32;
 * little endian), deflated with zlib when available and base64 encoded, like map/tiles.
 * Topic: out/vehicles/heatmap.
 */
void NetworkMqttPublishHeatmap()
{
	if (!NetworkMqttIsActive()) return;
	MqttHeatmap &hm = _mqtt_heatmap;
	if (_mqtt_heatmap_interval == 0 || hm.samples == 0) return;

	std::vector<std::pair<uint64_t, uint32_t>> entries(hm.counts.begin(), hm.counts.end());
	std::sort(entries.begin(), entries.end());
	const size_t n = entries.size();
	std::vector<uint8_t> packed(n * 10);
	uint8_t *tiles = packed.data(), *companies = tiles + n * 4, *kinds = companies + n, *counts = kinds + n;

	static const char *type_names[] = {"train", "road", "ship", "aircraft"};
	struct Totals { uint64_t state[3] = {}; uint32_t tiles = 0; };
	std::map<std::pair<uint8_t, uint8_t>, Totals> totals; // (company, type)
	for (size_t i = 0; i < n; i++) {
		const uint32_t tile = static_cast<uint32_t>(entries[i].first >> 16);
		const uint8_t company = static_cast<uint8_t>(entries[i].first >> 8);
		const uint8_t kind = static_cast<uint8_t>(entries[i].first);
		const uint32_t count = entries[i].second;
		for (int b = 0; b < 4; b++) {
			tiles[i * 4 + b] = static_cast<uint8_t>(tile >> (8 * b));
			counts[i * 4 + b] = static_cast<uint8_t>(count >> (8 * b));
		}
		companies[i] = company;
		kinds[i] = kind;
		Totals &t = totals[{company, kind & 3}];
		t.state[(kind >> 2) & 3] += count;
		t.tiles++;
	}
	nlohmann::json total_list = nlohmann::json::array();
	for (const auto &[key, t] : totals) {
		total_list.push_back({
			{"company", key.first}, {"type", type_names[key.second]},
			{"moving", t.state[MHS_MOVING]}, {"waiting", t.state[MHS_WAITING]}, {"loading", t.state[MHS_LOADING]},
			{"entries", t.tiles},
		});
	}

	std::string encoding = "base64";
	std::string data;
#if defined(WITH_ZLIB)
	if (!packed.empty()) {
		uLongf packed_len = compressBound(static_cast<uLong>(packed.size()));
		std::vector<uint8_t> deflated(packed_len);
		if (compress2(deflated.data(), &packed_len, packed.data(), static_cast<uLong>(packed.size()), 6) == Z_OK) {
			data = MqttBase64(deflated.data(), packed_len);
			encoding = "deflate+base64";
		}
	}
#endif
	if (encoding == "base64") data = MqttBase64(packed.data(), packed.size());

	EconTime::YearMonthDay ymd = EconTime::ConvertDateToYMD(EconTime::CurDate());
	MqttPublishJson("vehicles/heatmap", {
		{"year", ymd.year.base()},
		{"month", ymd.month + 1},
		{"date", MqttEconDate()},
		{"tick", _state_ticks.base()},
		{"from_date", hm.from_date},
		{"from_tick", hm.from_tick},
		{"interval", MqttHeatmapTicks()},
		{"ticks_per_day", DAY_TICKS * DayLengthFactor()},
		{"samples", hm.samples},
		{"sample_us", hm.sample_us},
		{"size_x", Map::SizeX()},
		{"size_y", Map::SizeY()},
		{"types", {"train", "road", "ship", "aircraft"}},
		{"states", {"moving", "waiting", "loading"}},
		{"entries", n},
		{"totals", std::move(total_list)},
		{"encoding", encoding},
		{"data", std::move(data)},
	});
	hm.Reset();
}
