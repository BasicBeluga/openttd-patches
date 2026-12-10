/* Builds each object of the grf-pipeline NewGRF (GRF id "BB\3D\01") in all its views, in a row of
 * flat tiles next to the biggest town, and scrolls the main view there. One row per object type. */
class PlaceObjects extends GSController {}

const GRFID = 0x42423D01;
const SPACING = 2;   // tiles between objects in a row

function PlaceObjects::FlatBlock(tile, w, h)
{
	for (local dx = 0; dx < w; dx++) {
		for (local dy = 0; dy < h; dy++) {
			local t = tile + GSMap.GetTileIndex(dx, dy);
			if (!GSMap.IsValidTile(t) || !GSTile.IsBuildable(t) || GSTile.GetSlope(t) != GSTile.SLOPE_FLAT) return false;
		}
	}
	return true;
}

function PlaceObjects::Start()
{
	this.Sleep(1);
	local types = [];
	for (local i = 0; i < 64; i++) {
		local t = GSObjectType.ResolveNewGRFID(GRFID, i);
		if (!GSObjectType.IsValidObjectType(t)) break;
		types.push(t);
	}
	GSLog.Info("PLACE types=" + types.len());
	local towns = GSTownList();
	towns.Valuate(GSTown.GetPopulation);
	towns.Sort(GSList.SORT_BY_VALUE, false);
	local centre = GSTown.GetLocation(towns.Begin());
	foreach (row, type in types) {
		local views = GSObjectType.GetViews(type);
		local w = views * SPACING, h = 2;
		local found = null;
		for (local r = 2; r < 40 && found == null; r++) {
			for (local dx = -r; dx <= r && found == null; dx++) {
				foreach (dy in [-r, r]) {
					local t = centre + GSMap.GetTileIndex(dx, dy);
					if (GSMap.IsValidTile(t) && this.FlatBlock(t, w, h)) { found = t; break; }
				}
			}
		}
		if (found == null) { GSLog.Error("PLACE no room for " + GSObjectType.GetName(type)); continue; }
		for (local v = 0; v < views; v++) {
			local t = found + GSMap.GetTileIndex(0, v * SPACING);
			local ok = GSObjectType.BuildObject(type, v, t);
			GSLog.Info("PLACE " + GSObjectType.GetName(type) + " view " + v + " at " + GSMap.GetTileX(t) + "," + GSMap.GetTileY(t) + (ok ? " ok" : " FAILED " + GSError.GetLastErrorString()));
		}
		GSViewport.ScrollTo(found + GSMap.GetTileIndex(0, (views - 1) * SPACING / 2));
	}
	GSLog.Info("PLACE done");
	while (true) this.Sleep(1000);
}
