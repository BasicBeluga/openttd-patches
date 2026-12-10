class BusTestAI extends AIInfo {
	function GetAuthor()      { return "openttd-patches MQTT test"; }
	function GetName()        { return "BusTestAI"; }
	function GetShortName()   { return "BTAI"; }
	function GetDescription() { return "Minimal test AI: runs intra-town bus services to generate gameplay and economy activity."; }
	function GetVersion()     { return 1; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "BusTestAI"; }
	function UseAsRandomAI()  { return false; }
}
RegisterAI(BusTestAI());
