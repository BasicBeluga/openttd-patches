/*
 * This file is part of OpenTTD.
 * OpenTTD is free software; you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, version 2.
 * OpenTTD is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
 * See the GNU General Public License for more details. You should have received a copy of the GNU General Public License along with OpenTTD. If not, see <https://www.gnu.org/licenses/old-licenses/gpl-2.0>.
 */

/** @file network_mqtt.h Experimental MQTT bridge: pushes server events to an MQTT broker and accepts inbound messages. */

#ifndef NETWORK_MQTT_H
#define NETWORK_MQTT_H

#include <cstdint>
#include <string>
#include <string_view>

/*
 * Topic layout, relative to the configured prefix (default "openttd"):
 *   <prefix>/out/status      "online" / "offline" (retained, offline is the last will)
 *   <prefix>/out/<event>     JSON event published by the server (gamescript, cmd, chat, company/new, client/join, ...)
 *   <prefix>/in/gamescript   JSON delivered to the GameScript as an admin port event (GSEventAdminPort)
 *   <prefix>/in/console      console command executed on the server (only when explicitly allowed)
 *   <prefix>/out/vehicle/... arrive/depart events (only when enabled: high volume)
 *   <prefix>/out/vehicles/heatmap  monthly per-tile vehicle presence counts
 */

bool NetworkMqttIsAvailable();
bool NetworkMqttIsActive();
bool NetworkMqttConnect(std::string_view host, uint16_t port, std::string_view prefix);
void NetworkMqttDisconnect();
void NetworkMqttSetAllowConsole(bool allow);
void NetworkMqttPrintStatus();
void NetworkMqttPublish(std::string_view subtopic, std::string_view payload, bool retain = false);
void NetworkMqttLoop();
void NetworkMqttSetVehicleEvents(bool enabled);
bool NetworkMqttVehicleEventsEnabled();

/* network_mqtt_game.cpp: read-only publishers built from game state. */
struct Vehicle;
void NetworkMqttVehicleArrived(const Vehicle *v);
void NetworkMqttVehicleIncome(const Vehicle *v, int64_t income);
void NetworkMqttVehicleDeparting(const Vehicle *v);
void NetworkMqttSharingFee(const Vehicle *v, uint16_t infra_owner, uint32_t station, int64_t cost_fract);
void NetworkMqttPublishFleet();
void NetworkMqttPublishCargo();
void NetworkMqttPublishIndustries();
void NetworkMqttPublishMap();
void NetworkMqttWaitForMap();
void NetworkMqttMapReport();
static constexpr uint32_t MQTT_HEATMAP_DAILY = UINT32_MAX; ///< Heatmap interval meaning one sample per game day.
void NetworkMqttTick();
void NetworkMqttPublishHeatmap();
void NetworkMqttSetHeatmapInterval(uint32_t ticks);
uint32_t NetworkMqttHeatmapInterval();

#endif /* NETWORK_MQTT_H */
