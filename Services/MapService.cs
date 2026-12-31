using System.Globalization;
using System.Text.Json;
using Squawk.Config;

namespace Squawk.Services;

/// <param name="Class">I = interstate, U = US highway, S = state route, other = local freeway.</param>
public record Road(string Class, string Number, List<double[]> Line);   // Line = [lon, lat] points
public record City(string Name, string State, int Population, double Lon, double Lat);
public record MapData(List<List<double[]>> Boundaries, List<Road> Roads, List<City> Cities);

/// <summary>
/// The ground map: state lines and coastline, major highways, and cities. All from Esri's open
/// US layers (no API key), trimmed to the area around the radar. Each layer is stored on disk
/// and reused across runs; this data is effectively static, so stored copies are kept for a year.
/// </summary>
public class MapService(HttpClient http, AppConfig config, GeoService geo)
{
    private const string Esri = "https://services.arcgis.com/P3ePLMYs2RVChkJx/arcgis/rest/services/";
    private const int MaxCities = 150;
    private static readonly TimeSpan Lifetime = TimeSpan.FromDays(365);

    private readonly SemaphoreSlim _gate = new(1, 1);
    private string? _key;
    private MapData? _data;

    public async Task<MapData> GetAsync(CancellationToken ct)
    {
        double lat = config.Location.Latitude, lon = config.Location.Longitude, radius = config.Radar.RadiusKm;
        string key = string.Create(CultureInfo.InvariantCulture, $"{lat:F3}_{lon:F3}_{radius:F0}");

        await _gate.WaitAsync(ct);
        try
        {
            if (_key == key && _data != null) return _data;

            var box = geo.BoundingBox(lat, lon, radius);
            // Detail scaled to the view: about 1/1000 of the radius, fine enough to zoom in several times.
            double simplify = radius / 1000 / 111.0;
            bool Near(double[] pt) => geo.HaversineDistance(lat, lon, pt[1], pt[0]) <= radius * 1.15;

            var (boundaries, c1) = await DiskCache.GetAsync($"boundaries_v2_{key}.json", Lifetime, async () =>
            {
                var features = await ArcGis.QueryAsync(http, Esri + "USA_Census_States/FeatureServer/0",
                    "1=1", "STATE_ABBR", box, simplify, ct);
                return features.SelectMany(ArcGis.Polygons).SelectMany(polygon => polygon)
                    .Where(ring => ring.Count >= 6)      // drop specks: tiny islands reduced to a triangle or two
                    .SelectMany(ring => Trim(ring, Near)).ToList();
            }, ct);

            var (roads, c2) = await DiskCache.GetAsync($"roads_v2_{key}.json", Lifetime, async () =>
            {
                var features = await ArcGis.QueryAsync(http, Esri + "USA_Freeway_System/FeatureServer/1",
                    "1=1", "CLASS,NUMBER", box, simplify, ct);
                return features.SelectMany(f =>
                {
                    var p = f.GetProperty("properties");
                    string cls = Text(p, "CLASS"), number = Text(p, "NUMBER");
                    return ArcGis.Lines(f).SelectMany(line => Trim(line, Near)).Select(line => new Road(cls, number, line));
                }).ToList();
            }, ct);

            var (cities, c3) = await DiskCache.GetAsync($"cities_{key}.json", Lifetime, async () =>
            {
                var features = await ArcGis.QueryAsync(http, Esri + "USA_Major_Cities_/FeatureServer/0",
                    "1=1", "NAME,STATE_ABBR,POPULATION", box, 0, ct);
                return features
                    .Where(f => f.TryGetProperty("geometry", out var g) && g.ValueKind == JsonValueKind.Object)
                    .Select(f =>
                    {
                        var p = f.GetProperty("properties");
                        var xy = f.GetProperty("geometry").GetProperty("coordinates");
                        int pop = p.TryGetProperty("POPULATION", out var v) && v.ValueKind == JsonValueKind.Number ? (int)v.GetDouble() : 0;
                        return new City(Text(p, "NAME"), Text(p, "STATE_ABBR"), pop,
                            Math.Round(xy[0].GetDouble(), 4), Math.Round(xy[1].GetDouble(), 4));
                    })
                    .Where(c => geo.HaversineDistance(lat, lon, c.Lat, c.Lon) <= radius)
                    .OrderByDescending(c => c.Population).Take(MaxCities).ToList();
            }, ct);

            var data = new MapData(boundaries, roads, cities);
            // Out-of-date fallbacks aren't remembered, so the next page load tries again.
            if (c1 && c2 && c3) (_key, _data) = (key, data);
            return data;
        }
        finally { _gate.Release(); }
    }

    private static string Text(JsonElement props, string name) =>
        props.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString()!.Trim() : "";

    /// <summary>Splits a line into the stretches that pass near the radar's circle.</summary>
    private static IEnumerable<List<double[]>> Trim(List<double[]> line, Func<double[], bool> near)
    {
        List<double[]>? run = null;
        foreach (var pt in line)
        {
            if (near(pt)) (run ??= []).Add(pt);
            else { if (run is { Count: >= 2 }) yield return run; run = null; }
        }
        if (run is { Count: >= 2 }) yield return run;
    }
}
