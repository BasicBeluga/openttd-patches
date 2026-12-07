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
| `<prefix>/out/cmd` | out | every command sent for execution: `client_id`, `company`, `cmd`, `tile`, `x`, `y`, `frame`. Logged when queued, so commands that later fail during execution still appear |
| `<prefix>/out/economy/monthly` | out | at each month start: per company money, loan, profit this year, current-quarter income/expenses/cargo (reset at each quarter start, so read `last_quarter` in Jan/Apr/Jul/Oct), last completed quarter, company value, vehicle and station counts |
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

## Test harness: AI players on a sample map

`mqtt-test/` contains everything to repeat the test:

- `ai/BusTestAI`: a minimal original test AI that runs bus services inside towns
  (stops, depot, buses, adding buses to busy lines).
- `game/MqttEcho`: the echo GameScript above.
- `test.cfg`: sample map, 256x256 temperate starting 1990, generated from a fixed seed.
- `run.sh [seconds] [AIs] [seed]`: starts a local broker and a headless server, connects
  the bridge, starts the AIs, records all MQTT traffic to `mqtt-test/out/mqtt.log`,
  saves the map as `mqtt-test/save/sample_map.sav`, then prints a summary (`analyze.py`).
- `sample_map.sav`: that map after 7 game months with 3 BusTestAI companies (seed 12345).
  Resume it with `LOAD=mqtt-test/sample_map.sav mqtt-test/run.sh`.

The server runs at normal speed: one game month is about one real minute.
AIs from BaNaNaS can be used too (`start_ai <name>`), but the content service needs
TCP port 3978, which the cloud environment's HTTPS-only proxy cannot carry.
