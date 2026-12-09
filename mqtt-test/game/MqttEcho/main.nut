class MqttEcho extends GSController {
	function Start() {
		GSAdmin.Send({hello = "gs started"});
		while (true) {
			while (GSEventController.IsEventWaiting()) {
				local e = GSEventController.GetNextEvent();
				if (e.GetEventType() == GSEvent.ET_ADMIN_PORT) {
					local data = GSEventAdminPort.Convert(e).GetObject();
					if (data != null && "sign" in data) GSSign.BuildSign(GSMap.GetTileIndex(10, 10), data.sign);
					GSAdmin.Send({echo = data, tick = GSController.GetTick()});
				}
			}
			this.Sleep(1);
		}
	}
}
