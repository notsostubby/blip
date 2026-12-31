using System.Globalization;
using System.Text.Json;

namespace Squawk.Services;

/// <summary>Minimal client for ArcGIS feature-service queries: bounding box in, GeoJSON features out.</summary>
public static class ArcGis
{
    /// <summary>
    /// Returns every feature intersecting the box, following the service's paging.
    /// <paramref name="simplifyDegrees"/> lets the server thin out vertices closer together than that.
    /// </summary>
    public static async Task<List<JsonElement>> QueryAsync(
        HttpClient http, string layerUrl, string where, string outFields,
        (double MinLat, double MaxLat, double MinLon, double MaxLon) box,
        double simplifyDegrees, CancellationToken ct)
    {
        string F(double v) => v.ToString("0.#####", CultureInfo.InvariantCulture);

        var result = new List<JsonElement>();
        for (int offset = 0; ; )
        {
            var query = new Dictionary<string, string>
            {
                ["where"] = where,
                ["geometry"] = $"{F(box.MinLon)},{F(box.MinLat)},{F(box.MaxLon)},{F(box.MaxLat)}",
                ["geometryType"] = "esriGeometryEnvelope",
                ["inSR"] = "4326",
                ["spatialRel"] = "esriSpatialRelIntersects",
                ["outFields"] = outFields,
                ["outSR"] = "4326",
                ["geometryPrecision"] = "4",
                ["orderByFields"] = "OBJECTID",
                ["resultOffset"] = offset.ToString(CultureInfo.InvariantCulture),
                ["f"] = "geojson",
            };
            if (simplifyDegrees > 0) query["maxAllowableOffset"] = F(simplifyDegrees);
            string url = layerUrl + "/query?" + await new FormUrlEncodedContent(query).ReadAsStringAsync(ct);

            using var doc = JsonDocument.Parse(await http.GetStringAsync(url, ct));
            var root = doc.RootElement;
            if (!root.TryGetProperty("features", out var features))
            {
                // ArcGIS reports failures (including its per-minute request quota) as a 200 with an error body.
                bool busy = root.TryGetProperty("error", out var err)
                    && err.TryGetProperty("code", out var code) && code.ValueKind == JsonValueKind.Number && code.GetInt32() == 429;
                throw new HttpRequestException(busy
                    ? "the data service is rate-limiting requests; it will be retried shortly"
                    : "the data service returned an unexpected response");
            }

            int count = 0;
            foreach (var feature in features.EnumerateArray())
            {
                count++;
                result.Add(feature.Clone());
            }

            bool more = root.TryGetProperty("exceededTransferLimit", out var x) && x.ValueKind == JsonValueKind.True
                || root.TryGetProperty("properties", out var p)
                   && p.TryGetProperty("exceededTransferLimit", out var y) && y.ValueKind == JsonValueKind.True;
            if (!more || count == 0) break;
            offset += count;
        }
        return result;
    }

    /// <summary>The lines of a GeoJSON LineString or MultiLineString feature, as [lon, lat] points.</summary>
    public static IEnumerable<List<double[]>> Lines(JsonElement feature)
    {
        if (!feature.TryGetProperty("geometry", out var geom) || geom.ValueKind != JsonValueKind.Object) yield break;
        string type = geom.GetProperty("type").GetString() ?? "";
        var coords = geom.GetProperty("coordinates");
        IEnumerable<JsonElement> lines = type == "MultiLineString" ? coords.EnumerateArray()
                                       : type == "LineString" ? [coords]
                                       : [];
        foreach (var line in lines)
            yield return line.EnumerateArray().Select(pt => new[] { pt[0].GetDouble(), pt[1].GetDouble() }).ToList();
    }

    /// <summary>The polygons of a GeoJSON Polygon or MultiPolygon feature, each as rings of [lon, lat] points.</summary>
    public static IEnumerable<List<List<double[]>>> Polygons(JsonElement feature)
    {
        if (!feature.TryGetProperty("geometry", out var geom) || geom.ValueKind != JsonValueKind.Object) yield break;
        string type = geom.GetProperty("type").GetString() ?? "";
        var coords = geom.GetProperty("coordinates");
        IEnumerable<JsonElement> polygons = type == "MultiPolygon" ? coords.EnumerateArray()
                                          : type == "Polygon" ? [coords]
                                          : [];
        foreach (var polygon in polygons)
            yield return polygon.EnumerateArray()
                .Select(ring => ring.EnumerateArray()
                    .Select(pt => new[] { pt[0].GetDouble(), pt[1].GetDouble() }).ToList())
                .ToList();
    }
}

/// <summary>
/// A list stored as a JSON file and reused across runs. A copy older than the lifetime is
/// refreshed, but stays in use if the refresh fails.
/// </summary>
public static class DiskCache
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    public static string Directory => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "blip");

    /// <returns>The data, and whether it is current (false = an out-of-date copy used as a fallback).</returns>
    public static async Task<(List<T> Data, bool Current)> GetAsync<T>(
        string fileName, TimeSpan lifetime, Func<Task<List<T>>> fetch, CancellationToken ct)
    {
        string file = Path.Combine(Directory, fileName);
        List<T>? stored = null;
        if (File.Exists(file))
        {
            try { stored = JsonSerializer.Deserialize<List<T>>(await File.ReadAllTextAsync(file, ct), Json); }
            catch (JsonException) { /* unreadable copy: fetch again */ }

            if (stored != null && DateTime.UtcNow - File.GetLastWriteTimeUtc(file) < lifetime)
                return (stored, true);
        }

        List<T> fresh;
        try
        {
            fresh = await fetch();
        }
        catch (Exception ex) when (stored != null && ex is HttpRequestException or TaskCanceledException or JsonException or IOException
                                   && !ct.IsCancellationRequested)
        {
            return (stored!, false);
        }

        System.IO.Directory.CreateDirectory(Directory);
        await File.WriteAllTextAsync(file, JsonSerializer.Serialize(fresh, Json), ct);
        return (fresh, true);
    }
}
