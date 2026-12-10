/*
 * This file is part of OpenTTD.
 * OpenTTD is free software; you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, version 2.
 * OpenTTD is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
 * See the GNU General Public License for more details. You should have received a copy of the GNU General Public License along with OpenTTD. If not, see <https://www.gnu.org/licenses/old-licenses/gpl-2.0>.
 */

/** @file network_mqtt.cpp Experimental MQTT bridge, using libmosquitto (EDL-1.0 / BSD-3-Clause licensed). */

#include "../stdafx.h"
#include "network_mqtt.h"
#include "../console_func.h"
#include "../console_type.h"

#ifdef WITH_MOSQUITTO
#include "core/config.h"
#include "../game/game.hpp"
#include "../script/api/script_event_types.hpp"
#include "../openttd.h"
#include <mosquitto.h>
#include <atomic>
#include <deque>
#include <mutex>
#endif

#include "../safeguards.h"

#ifdef WITH_MOSQUITTO

/** A message received from the broker, waiting to be handled on the game thread. */
struct MqttInbound {
	std::string topic;
	std::string payload;
};

static constexpr size_t MQTT_MAX_INBOUND_QUEUE = 1024; ///< Drop inbound messages beyond this many unprocessed ones.

static struct mosquitto *_mqtt = nullptr;   ///< Client handle; only touched from the game thread.
static std::string _mqtt_prefix;            ///< Topic prefix; written only while no network thread runs.
static std::string _mqtt_host;              ///< Broker host, for status output.
static uint16_t _mqtt_port = 0;             ///< Broker port, for status output.
static std::atomic<bool> _mqtt_connected{false};
static std::atomic<bool> _mqtt_map_pending{false}; ///< Publish the map on the game thread after (re)connecting.
static bool _mqtt_allow_console = false;    ///< Whether <prefix>/in/console may execute console commands.
static bool _mqtt_lib_initialised = false;
static bool _mqtt_vehicle_events = false; ///< Whether to publish per-vehicle arrive/depart events.

static std::mutex _mqtt_inbound_mutex;
static std::deque<MqttInbound> _mqtt_inbound; ///< Filled by the libmosquitto thread, drained by NetworkMqttLoop.
static std::atomic<uint32_t> _mqtt_dropped{0};

/* The callbacks below run on libmosquitto's own network thread. They must not touch game state. */

static void MqttOnConnect(struct mosquitto *mosq, void *, int rc)
{
	if (rc != 0) return;
	_mqtt_connected = true;
	_mqtt_map_pending = true;
	std::string status = _mqtt_prefix + "/out/status";
	mosquitto_publish(mosq, nullptr, status.c_str(), 6, "online", 1, true);
	std::string in = _mqtt_prefix + "/in/#";
	mosquitto_subscribe(mosq, nullptr, in.c_str(), 1);
}

static void MqttOnDisconnect(struct mosquitto *, void *, int)
{
	_mqtt_connected = false;
}

static void MqttOnMessage(struct mosquitto *, void *, const struct mosquitto_message *msg)
{
	MqttInbound in;
	in.topic = msg->topic;
	if (msg->payload != nullptr && msg->payloadlen > 0) in.payload.assign(static_cast<const char *>(msg->payload), msg->payloadlen);

	std::lock_guard<std::mutex> lock(_mqtt_inbound_mutex);
	if (_mqtt_inbound.size() >= MQTT_MAX_INBOUND_QUEUE) {
		_mqtt_dropped++;
		return;
	}
	_mqtt_inbound.push_back(std::move(in));
}

bool NetworkMqttIsAvailable()
{
	return true;
}

bool NetworkMqttIsActive()
{
	return _mqtt != nullptr && _mqtt_connected;
}

bool NetworkMqttConnect(std::string_view host, uint16_t port, std::string_view prefix)
{
	NetworkMqttDisconnect();

	if (!_mqtt_lib_initialised) {
		mosquitto_lib_init();
		_mqtt_lib_initialised = true;
	}

	_mqtt_prefix = prefix;
	_mqtt_host = host;
	_mqtt_port = port;

	_mqtt = mosquitto_new(nullptr, true, nullptr);
	if (_mqtt == nullptr) {
		IConsolePrint(CC_ERROR, "MQTT: could not create client.");
		return false;
	}

	mosquitto_connect_callback_set(_mqtt, MqttOnConnect);
	mosquitto_disconnect_callback_set(_mqtt, MqttOnDisconnect);
	mosquitto_message_callback_set(_mqtt, MqttOnMessage);
	mosquitto_reconnect_delay_set(_mqtt, 1, 30, true);

	std::string status = _mqtt_prefix + "/out/status";
	mosquitto_will_set(_mqtt, status.c_str(), 7, "offline", 1, true);

	int rc = mosquitto_connect_async(_mqtt, _mqtt_host.c_str(), port, 30);
	if (rc == MOSQ_ERR_SUCCESS) rc = mosquitto_loop_start(_mqtt);
	if (rc != MOSQ_ERR_SUCCESS) {
		IConsolePrint(CC_ERROR, "MQTT: could not connect to {}:{}: {}", _mqtt_host, port, mosquitto_strerror(rc));
		mosquitto_destroy(_mqtt);
		_mqtt = nullptr;
		return false;
	}

	NetworkMqttSetHeatmapInterval(NetworkMqttHeatmapInterval()); // count the heatmap from now on
	IConsolePrint(CC_INFO, "MQTT: connecting to {}:{} with topic prefix '{}'.", _mqtt_host, port, _mqtt_prefix);
	return true;
}

void NetworkMqttDisconnect()
{
	NetworkMqttWaitForMap();
	if (_mqtt == nullptr) return;

	if (_mqtt_connected) {
		std::string status = _mqtt_prefix + "/out/status";
		mosquitto_publish(_mqtt, nullptr, status.c_str(), 7, "offline", 1, true);
	}
	mosquitto_disconnect(_mqtt);
	mosquitto_loop_stop(_mqtt, false);
	mosquitto_destroy(_mqtt);
	_mqtt = nullptr;
	_mqtt_connected = false;

	std::lock_guard<std::mutex> lock(_mqtt_inbound_mutex);
	_mqtt_inbound.clear();
}

void NetworkMqttSetAllowConsole(bool allow)
{
	_mqtt_allow_console = allow;
}

void NetworkMqttSetVehicleEvents(bool enabled)
{
	_mqtt_vehicle_events = enabled;
}

bool NetworkMqttVehicleEventsEnabled()
{
	return _mqtt_vehicle_events;
}

void NetworkMqttPrintStatus()
{
	if (_mqtt == nullptr) {
		IConsolePrint(CC_INFO, "MQTT: not configured.");
		return;
	}
	IConsolePrint(CC_INFO, "MQTT: broker {}:{}, prefix '{}', {}, inbound console commands {}, vehicle events {}, {} inbound messages dropped.",
			_mqtt_host, _mqtt_port, _mqtt_prefix, _mqtt_connected ? "connected" : "not connected",
			_mqtt_allow_console ? "ALLOWED" : "disabled", _mqtt_vehicle_events ? "on" : "off", _mqtt_dropped.load());
	const uint32_t heatmap = NetworkMqttHeatmapInterval();
	IConsolePrint(CC_INFO, "MQTT: vehicle heatmap {}.", heatmap == 0 ? "off" : (heatmap == MQTT_HEATMAP_DAILY ? "sampled daily" : fmt::format("sampled every {} ticks", heatmap)));
}

void NetworkMqttPublish(std::string_view subtopic, std::string_view payload, bool retain)
{
	if (!NetworkMqttIsActive()) return;

	std::string topic = _mqtt_prefix;
	topic += "/out/";
	topic += subtopic;
	/* QoS 0: analytics events are fire-and-forget; libmosquitto queues them for its network thread. */
	mosquitto_publish(_mqtt, nullptr, topic.c_str(), static_cast<int>(payload.size()), payload.data(), 0, retain);
}

/** Handle inbound messages on the game thread. Called once per game loop. */
void NetworkMqttLoop()
{
	if (_mqtt == nullptr) return;

	NetworkMqttMapReport();
	if (_mqtt_map_pending && _mqtt_connected && _game_mode == GameMode::Normal) {
		_mqtt_map_pending = false;
		NetworkMqttPublishMap();
	}

	std::deque<MqttInbound> work;
	{
		std::lock_guard<std::mutex> lock(_mqtt_inbound_mutex);
		if (_mqtt_inbound.empty()) return;
		work.swap(_mqtt_inbound);
	}

	const std::string gs_topic = _mqtt_prefix + "/in/gamescript";
	const std::string console_topic = _mqtt_prefix + "/in/console";

	for (const MqttInbound &msg : work) {
		if (msg.topic == gs_topic) {
			if (msg.payload.size() >= NETWORK_GAMESCRIPT_JSON_LENGTH) continue;
			Game::NewEvent(new ScriptEventAdminPort(msg.payload));
		} else if (msg.topic == console_topic) {
			if (!_mqtt_allow_console) {
				NetworkMqttPublish("error", "{\"error\":\"console commands over MQTT are disabled\"}");
				continue;
			}
			IConsolePrint(CC_INFO, "MQTT: executing console command: {}", msg.payload);
			IConsoleCmdExec(msg.payload);
		}
	}
}

#else /* WITH_MOSQUITTO */

bool NetworkMqttIsAvailable() { return false; }
bool NetworkMqttIsActive() { return false; }
bool NetworkMqttConnect(std::string_view, uint16_t, std::string_view)
{
	IConsolePrint(CC_ERROR, "MQTT: this build was compiled without libmosquitto.");
	return false;
}
void NetworkMqttDisconnect() {}
void NetworkMqttSetAllowConsole(bool) {}
void NetworkMqttSetVehicleEvents(bool) {}
bool NetworkMqttVehicleEventsEnabled() { return false; }
void NetworkMqttPrintStatus() { IConsolePrint(CC_INFO, "MQTT: this build was compiled without libmosquitto."); }
void NetworkMqttPublish(std::string_view, std::string_view, bool) {}
void NetworkMqttLoop() {}

#endif /* WITH_MOSQUITTO */
