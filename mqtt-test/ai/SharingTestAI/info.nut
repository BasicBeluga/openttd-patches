class SharingTestAI extends AIInfo {
	function GetAuthor()      { return "openttd-patches MQTT test"; }
	function GetName()        { return "SharingTestAI"; }
	function GetShortName()   { return "SHTA"; }
	function GetDescription() { return "Test AI for infrastructure sharing: runs buses between other companies' bus stops, so it pays sharing fees."; }
	function GetVersion()     { return 2; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "SharingTestAI"; }
	function UseAsRandomAI()  { return false; }
}
RegisterAI(SharingTestAI());
