class PlaceObjects extends GSInfo {
	function GetAuthor()      { return "grf-pipeline"; }
	function GetName()        { return "PlaceObjects"; }
	function GetDescription() { return "Builds every view of every object in the grf-pipeline NewGRF next to the biggest town, for screenshots."; }
	function GetVersion()     { return 1; }
	function GetDate()        { return "2026-12-10"; }
	function CreateInstance() { return "PlaceObjects"; }
	function GetShortName()   { return "PLOB"; }
	function GetAPIVersion()  { return "14"; }
}
RegisterGS(PlaceObjects());
