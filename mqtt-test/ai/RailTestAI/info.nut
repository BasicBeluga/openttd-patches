class RailTestAI extends AIInfo {
	function GetAuthor()      { return "openttd-patches MQTT test"; }
	function GetName()        { return "RailTestAI"; }
	function GetShortName()   { return "RTAI"; }
	function GetDescription() { return "Test AI: passenger rail from towns to one hub station, with feeder buses, to give cargodist transfers to show."; }
	function GetVersion()     { return 1; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "RailTestAI"; }
	function UseAsRandomAI()  { return false; }
}
RegisterAI(RailTestAI());
