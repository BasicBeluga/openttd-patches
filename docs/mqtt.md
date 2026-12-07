# Experimental MQTT bridge

Status: feasibility spike. Server-side only.

The server can push events to an MQTT broker and accept inbound messages,
instead of an external tool polling a GameScript. It uses
[libmosquitto](https://mosquitto.org/), which is dual licensed EPL-2.0 / EDL-1.0.
OpenTTD uses it under EDL-1.0 (BSD-3-Clause), which is GPLv2 compatible.
The bridge is optional: CMake enables it (`WITH_MOSQUITTO`) when it finds `libmosquitto-dev`.

## Usage (server console)

    mqtt connect <host> [<port>] [<topic prefix>]   # default port 1883, prefix "openttd"
    mqtt status
    mqtt allow_console on|off                         # off by default
    mqtt publish <subtopic> <payload>
    mqtt disconnect

## Topics

| Topic | Direction | Content |
|---|---|---|
| `<prefix>/out/status` | out | `online` / `offline` (retained; `offline` is the last will) |
| `<prefix>/out/gamescript` | out | JSON sent by the GameScript with `GSAdmin.Send()` |
| `<prefix>/out/cmd` | out | every executed command: `client_id`, `company`, `cmd`, `tile`, `x`, `y`, `frame` |
| `<prefix>/out/chat` | out | chat messages |
| `<prefix>/out/client/join`, `client/quit` | out | client connects and disconnects |
| `<prefix>/out/company/new`, `company/remove` | out | company lifecycle |
| `<prefix>/out/console` | out | server console output (dedicated servers) |
| `<prefix>/out/error` | out | bridge errors |
| `<prefix>/in/gamescript` | in | JSON delivered to the GameScript as `GSEventAdminPort` |
| `<prefix>/in/console` | in | console command run on the server; only when `allow_console` is on |

`in/console` gives anyone who can publish to the broker full control of the server.
Only enable it with an authenticated, access-controlled broker.

## Threading

libmosquitto runs its own network thread (`mosquitto_loop_start`). Publishing from the
game thread is thread safe. Inbound messages are queued (capped at 1024) and handled on the
game thread from `NetworkBackgroundLoop()`, so they never touch game state concurrently.

## Measured

On a local broker, an MQTT → GameScript → MQTT round trip had a median of about 11 ms
(20 runs, max 20 ms). That is under one game tick.

## Echo GameScript used for testing

```squirrel
class MqttEcho extends GSController {
	function Start() {
		while (true) {
			while (GSEventController.IsEventWaiting()) {
				local e = GSEventController.GetNextEvent();
				if (e.GetEventType() == GSEvent.ET_ADMIN_PORT) {
					local data = GSEventAdminPort.Convert(e).GetObject();
					GSAdmin.Send({echo = data, tick = GSController.GetTick()});
				}
			}
			this.Sleep(1);
		}
	}
}
```

    mosquitto_sub -v -t 'openttd/#' &
    mosquitto_pub -t openttd/in/gamescript -m '{"ping":1}'
