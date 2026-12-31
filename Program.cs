using System.Text.Json;
using Squawk.Config;
using Squawk.Models;
using Squawk.Services;

// blip — the same OpenSky radar as squawk, served to the browser as a 3D view.
//
// Location and range live in blip's own file (~/.config/blip/config.json) and
// default to KRDU with a 100-mile radius. OpenSky credentials can sit in the same file, or
// in the terminal squawk's file (~/.config/squawk/config.json), which this program never writes.

const double KmPerMile = 1.609344;

string appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
string userConfigPath = Path.Combine(appData, "blip", "config.json");
string squawkConfigPath = Path.Combine(appData, "squawk", "config.json");

// --lan and --https are bare switches (no value), so take them out before the key/value parser sees them.
bool https = args.Contains("--https");
bool lan = https || args.Contains("--lan");      // HTTPS only matters to other devices, so it implies --lan
args = args.Where(a => a is not ("--lan" or "--https")).ToArray();

var builder = WebApplication.CreateBuilder(new WebApplicationOptions
{
    Args = args,
    // Serve wwwroot from next to the binary/project no matter where it is launched from.
    ContentRootPath = Directory.Exists(Path.Combine(Directory.GetCurrentDirectory(), "wwwroot"))
        ? Directory.GetCurrentDirectory()
        : AppContext.BaseDirectory,
});

var appConfig = new AppConfig
{
    Location = { Name = "KRDU", Latitude = 35.8776, Longitude = -78.7875 },
    Radar = { RadiusKm = 100 * KmPerMile },
};

// OpenSky credentials never live in the project folder. They come from, in rising priority:
// the terminal squawk's config file if there is one, blip's own config file, and the
// BLIP_OpenSky__ClientId / BLIP_OpenSky__ClientSecret environment variables.
new ConfigurationBuilder()
    .AddJsonFile(squawkConfigPath, optional: true)
    .AddJsonFile(userConfigPath, optional: true)
    .AddEnvironmentVariables("BLIP_")
    .Build().GetSection("OpenSky").Bind(appConfig.OpenSky);

// Location and range: built-in defaults < own config file < command line.
var own = new ConfigurationBuilder()
    .AddJsonFile(userConfigPath, optional: true)
    .AddCommandLine(args, new Dictionary<string, string>
    {
        ["--lat"] = "Location:Latitude",
        ["--lon"] = "Location:Longitude",
        ["--radius"] = "RadiusMiles",
        ["--port"] = "Port",
    })
    .Build();
own.GetSection("Location").Bind(appConfig.Location);
own.GetSection("Radar").Bind(appConfig.Radar);
if (own.GetValue<double?>("RadiusMiles") is > 0 and var miles) appConfig.Radar.RadiusKm = miles * KmPerMile;

// Local-only by default: bind to loopback and reject requests addressed to any other host
// name. With --lan the server listens on every interface, and still only answers requests
// addressed to this machine's own names and addresses (which blocks DNS-rebinding pages).
int port = own.GetValue("Port", 5757);
var lanAddresses = new List<string>();
byte[]? authorityDer = null;
if (lan)
{
    lanAddresses = System.Net.NetworkInformation.NetworkInterface.GetAllNetworkInterfaces()
        .Where(n => n.OperationalStatus == System.Net.NetworkInformation.OperationalStatus.Up)
        .SelectMany(n => n.GetIPProperties().UnicastAddresses)
        .Select(a => a.Address)
        .Where(a => a.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork
                    && !System.Net.IPAddress.IsLoopback(a))
        .Select(a => a.ToString()).Distinct().ToList();
    string host = Environment.MachineName;
    builder.Configuration["AllowedHosts"] =
        string.Join(';', new[] { "localhost", "127.0.0.1", host, host + ".local" }.Concat(lanAddresses));
    if (https)
    {
        // Plain HTTP stays on the usual port; HTTPS (needed for the headset view) is on the next one.
        var certificate = LocalCertificate.Create(DiskCache.Directory, new[] { "localhost", host, host + ".local" },
            lanAddresses.Select(System.Net.IPAddress.Parse).Append(System.Net.IPAddress.Loopback));
        authorityDer = certificate.AuthorityDer;
        builder.WebHost.ConfigureKestrel(k =>
        {
            k.Listen(System.Net.IPAddress.Any, port);
            k.Listen(System.Net.IPAddress.Any, port + 1, l => l.UseHttps(certificate.Server));
        });
    }
    else builder.WebHost.UseUrls($"http://0.0.0.0:{port}");
}
else
{
    builder.Configuration["AllowedHosts"] = "localhost;127.0.0.1";
    builder.WebHost.UseUrls($"http://127.0.0.1:{port}");
}
builder.Logging.SetMinimumLevel(LogLevel.Warning);

builder.Services.AddSingleton(appConfig);
builder.Services.AddSingleton<GeoService>();
builder.Services.AddHttpClient<OpenSkyService>();
builder.Services.AddHttpClient<AirspaceService>(c => c.Timeout = TimeSpan.FromSeconds(60));
builder.Services.AddHttpClient<MapService>(c => c.Timeout = TimeSpan.FromSeconds(60));
builder.Services.AddHttpClient<TerrainService>(c => c.Timeout = TimeSpan.FromSeconds(60));
builder.Services.AddHttpClient<AirportService>(c => c.Timeout = TimeSpan.FromSeconds(30));
builder.Services.AddSingleton<RadarState>();

var app = builder.Build();
app.UseDefaultFiles();
app.UseStaticFiles();

app.MapGet("/api/state", async (RadarState state, bool? force, CancellationToken ct) =>
    Results.Json(await state.GetAsync(force == true, ct)));

// Created lazily and kept, so its in-memory cache survives between requests.
AirspaceService? airspace = null;
app.MapGet("/api/airspace", async (IServiceProvider sp, CancellationToken ct) =>
{
    try
    {
        airspace ??= sp.GetRequiredService<AirspaceService>();
        return Results.Json(new { volumes = await airspace.GetAsync(ct) });
    }
    catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException or IOException)
    {
        return Results.Json(new { error = $"Couldn't load FAA airspace data ({ex.Message})" }, statusCode: 502);
    }
});

MapService? map = null;
app.MapGet("/api/map", async (IServiceProvider sp, CancellationToken ct) =>
{
    try
    {
        map ??= sp.GetRequiredService<MapService>();
        return Results.Json(await map.GetAsync(ct));
    }
    catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException or IOException)
    {
        return Results.Json(new { error = $"Couldn't load map data ({ex.Message})" }, statusCode: 502);
    }
});

TerrainService? terrain = null;
app.MapGet("/api/terrain", async (IServiceProvider sp, CancellationToken ct) =>
{
    try
    {
        terrain ??= sp.GetRequiredService<TerrainService>();
        return Results.Bytes(await terrain.GetAsync(ct), "application/octet-stream");
    }
    catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException or IOException)
    {
        return Results.Json(new { error = $"Couldn't load terrain data ({ex.Message})" }, statusCode: 502);
    }
});

app.MapGet("/api/airport", async (string? code, AirportService airports, CancellationToken ct) =>
{
    try
    {
        return await airports.FindAsync(code, ct) is { } airport
            ? Results.Json(airport)
            : Results.Json(new { error = "No US airport found with that code." }, statusCode: 404);
    }
    catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException)
    {
        return Results.Json(new { error = $"Couldn't look up the airport ({ex.Message})" }, statusCode: 502);
    }
});

app.MapPost("/api/config", async (ConfigUpdate update, RadarState state) =>
{
    if (update.Latitude is < -90 or > 90 || update.Longitude is < -180 or > 180 ||
        double.IsNaN(update.Latitude) || double.IsNaN(update.Longitude))
        return Results.BadRequest(new { error = "Latitude must be -90..90 and longitude -180..180." });
    if (!(update.RadiusKm is >= 2 * KmPerMile - 0.01 and <= 300 * KmPerMile + 0.01))
        return Results.BadRequest(new { error = "Radius must be between 2 and 300 miles." });

    appConfig.Location.Name = string.IsNullOrWhiteSpace(update.Name) ? "Home" : update.Name.Trim();
    appConfig.Location.Latitude = update.Latitude;
    appConfig.Location.Longitude = update.Longitude;
    appConfig.Radar.RadiusKm = update.RadiusKm;

    // Only the location and range are rewritten; anything else in the file (OpenSky
    // credentials, a port) is kept as it was.
    var file = new System.Text.Json.Nodes.JsonObject();
    try
    {
        if (File.Exists(userConfigPath) &&
            System.Text.Json.Nodes.JsonNode.Parse(await File.ReadAllTextAsync(userConfigPath)) is System.Text.Json.Nodes.JsonObject existing)
            file = existing;
    }
    catch (JsonException) { /* unreadable: start again */ }
    file["Location"] = JsonSerializer.SerializeToNode(new { appConfig.Location.Latitude, appConfig.Location.Longitude, appConfig.Location.Name });
    file["Radar"] = JsonSerializer.SerializeToNode(new { appConfig.Radar.RadiusKm, appConfig.Radar.RefreshSeconds });
    Directory.CreateDirectory(Path.GetDirectoryName(userConfigPath)!);
    await File.WriteAllTextAsync(userConfigPath, file.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
    // The file may hold credentials, so keep it private to this user.
    if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(userConfigPath, UnixFileMode.UserRead | UnixFileMode.UserWrite);

    state.Invalidate();
    return Results.Ok(new { ok = true });
});

// The public half of the local certificate authority, for devices to install and trust.
if (authorityDer is not null)
    app.MapGet("/ca.crt", () => Results.File(authorityDer, "application/x-x509-ca-cert", "blip-local-authority.crt"));

Console.WriteLine();
Console.WriteLine($"  ◉ blip  →  http://localhost:{port}");
foreach (string address in lanAddresses)
    Console.WriteLine($"    on the network  →  http://{address}:{port}");
if (https)
{
    foreach (string address in lanAddresses)
        Console.WriteLine($"    headset (VR)    →  https://{address}:{port + 1}");
    Console.WriteLine($"    If the headset doesn't trust the page, install http://<address>:{port}/ca.crt on it.");
}
if (lan) Console.WriteLine("    Anyone on the network can view this page and change its location — there is no login.");
Console.WriteLine("    Ctrl+C to stop");
Console.WriteLine();

app.Run();

record ConfigUpdate(string? Name, double Latitude, double Longitude, double RadiusKm);

/// <summary>
/// Caches the latest OpenSky snapshot. Upstream is only queried when a browser asks and
/// the cache is older than the refresh interval, so a closed tab costs no API quota.
/// </summary>
class RadarState(AppConfig config, IServiceProvider services)
{
    private readonly SemaphoreSlim _gate = new(1, 1);
    private List<Aircraft> _aircraft = [];
    private DateTime _fetchedAt = DateTime.MinValue;   // last successful fetch
    private DateTime _attemptedAt = DateTime.MinValue; // last attempt, successful or not
    private string? _error;
    private OpenSkyService? _svc;

    public void Invalidate()
    {
        _aircraft = [];
        _fetchedAt = _attemptedAt = DateTime.MinValue;
        _error = null;
    }

    public async Task<object> GetAsync(bool force, CancellationToken ct)
    {
        var loc = config.Location;
        bool configured = loc.Latitude != 0.0 || loc.Longitude != 0.0;
        int refresh = Math.Max(10, config.Radar.RefreshSeconds);

        if (configured)
        {
            await _gate.WaitAsync(ct);
            try
            {
                double sinceAttempt = (DateTime.UtcNow - _attemptedAt).TotalSeconds;
                if (sinceAttempt >= refresh || (force && sinceAttempt >= 5))
                {
                    _attemptedAt = DateTime.UtcNow;
                    try
                    {
                        // Kept for the process lifetime so its OAuth token is reused between refreshes.
                        _svc ??= services.GetRequiredService<OpenSkyService>();
                        _aircraft = await _svc.GetNearbyAircraftAsync(ct);
                        _fetchedAt = DateTime.UtcNow;
                        _error = null;
                    }
                    catch (HttpRequestException ex) when (ex.StatusCode == System.Net.HttpStatusCode.TooManyRequests)
                    {
                        _error = "OpenSky rate limit reached — showing the last data received.";
                    }
                    catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException
                                               && !ct.IsCancellationRequested)
                    {
                        _error = $"Couldn't reach OpenSky ({ex.Message})";
                    }
                }
            }
            finally { _gate.Release(); }
        }

        double radius = config.Radar.RadiusKm;
        var now = DateTime.UtcNow;

        return new
        {
            configured,
            location = new { name = loc.Name, latitude = loc.Latitude, longitude = loc.Longitude },
            radiusKm = radius,
            refreshSeconds = refresh,
            authenticated = !string.IsNullOrEmpty(config.OpenSky.ClientId),
            hasData = _fetchedAt != DateTime.MinValue,
            ageSeconds = _fetchedAt == DateTime.MinValue ? 0 : (now - _fetchedAt).TotalSeconds,
            nextInSeconds = Math.Max(0, refresh - (now - _attemptedAt).TotalSeconds),
            error = _error,
            aircraft = _aircraft
                // Everything within the ground radius, at any altitude (OpenSkyService applies the radius).
                .Select(a => new { a, altKm = Math.Max(0, (a.GeoAltitude ?? a.BaroAltitude ?? 0) / 1000.0) })
                .Select(x => new
                {
                    id = x.a.Icao24,
                    callsign = x.a.DisplayCallsign,
                    country = x.a.OriginCountry,
                    distanceKm = x.a.DistanceKm,
                    bearing = x.a.BearingDeg,
                    x.altKm,
                    altKnown = (x.a.GeoAltitude ?? x.a.BaroAltitude).HasValue,
                    speed = x.a.Velocity,        // m/s
                    track = x.a.TrueTrack,       // degrees, 0 = north, clockwise
                    vrate = x.a.VerticalRate,    // m/s
                    squawk = string.IsNullOrWhiteSpace(x.a.Squawk) ? null : x.a.Squawk.Trim(),
                }),
        };
    }
}
