using System.Text.Json;
using System.Text.RegularExpressions;

namespace Squawk.Services;

public record Airport(string Code, string Name, string City, string State, double Latitude, double Longitude);

/// <summary>
/// Looks up a US airport by its FAA identifier (RDU, 5W5) or ICAO code (KRDU, PANC) in the
/// FAA's open "US_Airport" dataset.
/// </summary>
public partial class AirportService(HttpClient http)
{
    private const string QueryUrl =
        "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/US_Airport/FeatureServer/0/query";

    [GeneratedRegex("^[A-Z0-9]{2,4}$")]
    private static partial Regex CodePattern();

    /// <returns>The airport, or null if the code isn't a valid identifier or matches nothing.</returns>
    public async Task<Airport?> FindAsync(string? code, CancellationToken ct)
    {
        code = (code ?? "").Trim().ToUpperInvariant();
        if (!CodePattern().IsMatch(code)) return null;      // also keeps the query below safe to build

        // Accept either form: "RDU" also tries KRDU, "KRDU" also tries RDU.
        var clauses = new List<string> { $"IDENT='{code}'", $"ICAO_ID='{code}'" };
        if (code.Length == 3) clauses.Add($"ICAO_ID='K{code}'");
        if (code.Length == 4 && code[0] == 'K') clauses.Add($"IDENT='{code[1..]}'");

        var query = new Dictionary<string, string>
        {
            ["where"] = string.Join(" OR ", clauses),
            ["outFields"] = "IDENT,ICAO_ID,NAME,SERVCITY,STATE",
            ["outSR"] = "4326",
            ["f"] = "geojson",
        };
        string url = QueryUrl + "?" + await new FormUrlEncodedContent(query).ReadAsStringAsync(ct);
        using var doc = JsonDocument.Parse(await http.GetStringAsync(url, ct));
        if (!doc.RootElement.TryGetProperty("features", out var features))
            throw new HttpRequestException("the FAA airport service returned an unexpected response");

        static string Text(JsonElement props, string name) =>
            props.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString()!.Trim() : "";

        // An exact match on what was typed wins over the K-prefix guesses.
        return features.EnumerateArray()
            .Where(f => f.TryGetProperty("geometry", out var g) && g.ValueKind == JsonValueKind.Object)
            .Select(f =>
            {
                var p = f.GetProperty("properties");
                var xy = f.GetProperty("geometry").GetProperty("coordinates");
                string ident = Text(p, "IDENT"), icao = Text(p, "ICAO_ID");
                return (Exact: ident == code || icao == code,
                        Airport: new Airport(icao.Length > 0 ? icao : ident, Text(p, "NAME"), Text(p, "SERVCITY"), Text(p, "STATE"),
                                             Math.Round(xy[1].GetDouble(), 5), Math.Round(xy[0].GetDouble(), 5)));
            })
            .OrderByDescending(x => x.Exact)
            .Select(x => x.Airport)
            .FirstOrDefault();
    }
}
