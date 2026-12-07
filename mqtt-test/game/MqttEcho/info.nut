class MqttEcho extends GSInfo {
	function GetAuthor()      { return "test"; }
	function GetName()        { return "MqttEcho"; }
	function GetShortName()   { return "MQEC"; }
	function GetDescription() { return "Echoes admin port JSON back via GSAdmin.Send"; }
	function GetVersion()     { return 1; }
	function GetAPIVersion()  { return "17"; }
	function GetDate()        { return "2026-12-07"; }
	function CreateInstance() { return "MqttEcho"; }
}
RegisterGS(MqttEcho());
