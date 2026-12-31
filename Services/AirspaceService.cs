using System.Globalization;
using System.Text.Json;
using Squawk.Config;

namespace Squawk.Services;

/// <summary>One airspace volume: a flat outline with a floor and a ceiling.</summary>
/// <param name="Class">B, C, D, E for class airspace; R, P, W, MOA, ALERT for special-use airspace.</param>
public record AirspaceVolume(
    string Name, string? Ident, string Class, string Type,
    double LowerFt, bool LowerAgl,
    double? UpperFt, bool UpperAgl,          // null ceiling = "up to the overlying airspace"
    List<List<double[]>> Rings);             // [ring][point] = [lon, lat]; first ring is the outline, the rest are holes

/// <summary>
/// Airspace from the FAA's open data (US only, no API key): class B/C/D/E from "Class_Airspace"
/// and restricted, prohibited, warning, MOA and alert areas from "Special_Use_Airspace".
///
/// Results are stored on disk (~/.local/share/blip) and reused across runs; the FAA
/// revises this data on a 28-day cycle, so a stored copy is only refreshed once it is older
/// than that, and is kept in use if the refresh fails.
/// </summary>
public class AirspaceService(HttpClient http, AppConfig config, GeoService geo)
{
    private const string FaaServices = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/";
    private const string AltitudeFields = "UPPER_VAL,UPPER_UOM,UPPER_CODE,LOWER_VAL,LOWER_UOM,LOWER_CODE";
    private const double SimplifyDegrees = 0.002;   // ~200 m: plenty at this scale

    private readonly SemaphoreSlim _gate = new(1, 1);
    private string? _key;
    private List<AirspaceVolume>? _volumes;

    public async Task<List<AirspaceVolume>> GetAsync(CancellationToken ct)
    {
        var loc = config.Location;
        double radius = config.Radar.RadiusKm;
        string key = string.Create(CultureInfo.InvariantCulture, $"{loc.Latitude:F3}_{loc.Longitude:F3}_{radius:F0}");

        await _gate.WaitAsync(ct);
        try
        {
            if (_key == key && _volumes != null) return _volumes;

            var (data, current) = await DiskCache.GetAsync($"airspace_v2_{key}.json", TimeSpan.FromDays(28),
                () => FetchAsync(loc.Latitude, loc.Longitude, radius, ct), ct);
            // An out-of-date fallback isn't remembered, so the next page load tries the FAA again.
            if (current) (_key, _volumes) = (key, data);
            return data;
        }
        finally { _gate.Release(); }
    }

    private async Task<List<AirspaceVolume>> FetchAsync(double lat, double lon, double radiusKm, CancellationToken ct)
    {
        var box = geo.BoundingBox(lat, lon, radiusKm);
        var result = new List<AirspaceVolume>();

        var classes = await ArcGis.QueryAsync(http, FaaServices + "Class_Airspace/FeatureServer/0",
            "CLASS IN ('B','C','D','E')", "IDENT,NAME,CLASS,LOCAL_TYPE," + AltitudeFields, box, SimplifyDegrees, ct);
        foreach (var f in classes)
            result.AddRange(Parse(f, p => Str(p, "CLASS") ?? "", p => Str(p, "LOCAL_TYPE") ?? ""));

        var special = await ArcGis.QueryAsync(http, FaaServices + "Special_Use_Airspace/FeatureServer/0",
            "TYPE_CODE IN ('R','P','W','MOA','A')", "NAME,TYPE_CODE," + AltitudeFields, box, SimplifyDegrees, ct);
        foreach (var f in special)
            result.AddRange(Parse(f,
                p => Str(p, "TYPE_CODE") is "A" ? "ALERT" : Str(p, "TYPE_CODE") ?? "",   // "A" would read as Class A
                p => Str(p, "TYPE_CODE") switch
                {
                    "R" => "Restricted", "P" => "Prohibited", "W" => "Warning",
                    "MOA" => "Military operations area", "A" => "Alert", _ => "",
                }));

        return result;
    }

    private static string? Str(JsonElement props, string name) =>
        props.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

    // The two datasets disagree on types: numbers in one, numeric strings in the other.
    private static double? Num(JsonElement props, string name) =>
        !props.TryGetProperty(name, out var v) ? null
        : v.ValueKind == JsonValueKind.Number ? v.GetDouble()
        : v.ValueKind == JsonValueKind.String
          && double.TryParse(v.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out var d) ? d
        : null;

    private static IEnumerable<AirspaceVolume> Parse(
        JsonElement feature, Func<JsonElement, string> cls, Func<JsonElement, string> type)
    {
        var props = feature.GetProperty("properties");

        // Altitudes come as a value + unit (FT or FL) + reference (MSL, SFC = above ground, STD).
        // Negative sentinel values (-9998) mean "not specified".
        (double? Ft, bool Agl) Alt(string prefix)
        {
            double? v = Num(props, prefix + "_VAL");
            if (v is null or < 0) return (null, false);
            if (Str(props, prefix + "_UOM") == "FL") v *= 100;
            return (v, Str(props, prefix + "_CODE") == "SFC");
        }

        var (lower, lowerAgl) = Alt("LOWER");
        var (upper, upperAgl) = Alt("UPPER");

        foreach (var polygon in ArcGis.Polygons(feature))
        {
            var rings = polygon.Where(ring => ring.Count >= 4).ToList();
            if (rings.Count == 0) continue;
            yield return new AirspaceVolume(Str(props, "NAME") ?? "", Str(props, "IDENT"), cls(props), type(props),
                lower ?? 0, lowerAgl, upper, upperAgl, rings);
        }
    }
}
