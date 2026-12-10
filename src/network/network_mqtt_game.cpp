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
#include "../station_base.h"
#include "../strings_func.h"
#include "../date_func.h"
#include "../map_func.h"
#include "../cargotype.h"
#include "../settings_type.h"
#include "../linkgraph/linkgraph.h"
#include "../industry.h"
#include "../town.h"
#include "../3rdparty/nlohmann/json.hpp"

#include "table/strings.h"

#include <map>
#include <set>
#include <unordered_map>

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
		routes.push_back({
			{"route", ol->index.base()},
			{"company", first != nullptr ? first->owner.base() : 0},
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
