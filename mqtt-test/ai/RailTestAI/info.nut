class RailTestAI extends AIInfo {
	function GetAuthor()      { return "openttd-patches MQTT test"; }
	function GetName()        { return "RailTestAI"; }
	function GetShortName()   { return "RTAI"; }
	function GetDescription() { return "Test AI: multi-track passenger main lines through several towns, with signals, express and local services, an interchange between lines, feeder buses, bridges, and open access trains on other companies' lines when rail sharing is on."; }
	function GetVersion()     { return 2; }
	function MinVersionToLoad() { return 1; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "RailTestAI"; }
	function UseAsRandomAI()  { return false; }
	function GetSettings() {
		AddSetting({ name = "tracks", description = "Tracks per line (2-4; 0 = by the size of the towns)",
			min_value = 0, max_value = 4, default_value = 0, flags = CONFIG_INGAME });
	}
}
RegisterAI(RailTestAI());
