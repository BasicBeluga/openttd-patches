class FreightTestAI extends AIInfo {
	function GetAuthor()      { return "openttd-patches MQTT test"; }
	function GetName()        { return "FreightTestAI"; }
	function GetShortName()   { return "FTAI"; }
	function GetDescription() { return "Test AI: truck services from producing industries to industries that accept their cargo, preferring to pick up where it already delivers, so production chains get used. Works with any industry set."; }
	function GetVersion()     { return 1; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "FreightTestAI"; }
	function UseAsRandomAI()  { return false; }
}
RegisterAI(FreightTestAI());
