using System.Buffers.Binary;
using System.Collections.Concurrent;
using System.Globalization;
using System.IO.Compression;
using System.Runtime.InteropServices;
using Squawk.Config;

namespace Squawk.Services;

/// <summary>
/// Ground elevation as a square grid centred on the radar, built from the open "Terrain Tiles"
/// dataset on AWS (Mapzen terrarium PNG tiles; worldwide, no API key).
///
/// The grid has one sample every 100 m (coarser only if that would exceed MaxGridSize per
/// side). For a 100-mile radius that is about 3,220 × 3,220 samples from roughly 450 tiles,
/// so it is built once, stored on disk as a compact binary file, and reused across runs —
/// the ground doesn't change, so a stored copy is kept for a year.
/// </summary>
public class TerrainService(HttpClient http, AppConfig config)
{
    public const double TargetCellKm = 0.1;
    public const int MaxGridSize = 4097;
    private const int HeaderBytes = 16;
    private const string TileUrl = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{0}/{1}/{2}.png";
    private const int MaxTileZoom = 15;      // the finest level the tile set has
    private const double EarthRadiusKm = 6371.0;
    private static readonly TimeSpan Lifetime = TimeSpan.FromDays(365);

    private readonly SemaphoreSlim _gate = new(1, 1);
    private string? _key;
    private byte[]? _file;

    /// <summary>
    /// The grid as a binary blob, little-endian: int32 size N, int32 reserved, float64 half-width
    /// in km, then N×N int16 elevations in metres (sea is negative), row by row from south to
    /// north, each row west to east, covering the square from -halfWidth to +halfWidth km.
    /// </summary>
    public async Task<byte[]> GetAsync(CancellationToken ct)
    {
        double lat = config.Location.Latitude, lon = config.Location.Longitude, radius = config.Radar.RadiusKm;
        string key = string.Create(CultureInfo.InvariantCulture, $"{lat:F3}_{lon:F3}_{radius:F0}");

        await _gate.WaitAsync(ct);
        try
        {
            if (_key == key && _file != null) return _file;

            string path = Path.Combine(DiskCache.Directory, $"terrain_100m_{key}.bin");
            byte[]? stored = File.Exists(path) ? await File.ReadAllBytesAsync(path, ct) : null;
            if (stored != null && !IsValid(stored)) stored = null;

            if (stored != null && DateTime.UtcNow - File.GetLastWriteTimeUtc(path) < Lifetime)
            {
                (_key, _file) = (key, stored);
                return stored;
            }

            byte[] fresh;
            try
            {
                fresh = await BuildAsync(lat, lon, radius, ct);
            }
            catch (Exception ex) when (stored != null && ex is HttpRequestException or TaskCanceledException or IOException
                                       && !ct.IsCancellationRequested)
            {
                return stored!;     // out of date, but far better than nothing; retried next time
            }

            Directory.CreateDirectory(DiskCache.Directory);
            await File.WriteAllBytesAsync(path, fresh, ct);
            (_key, _file) = (key, fresh);
            return fresh;
        }
        finally { _gate.Release(); }
    }

    private static bool IsValid(byte[] file)
    {
        if (file.Length < HeaderBytes) return false;
        int n = BinaryPrimitives.ReadInt32LittleEndian(file);
        return n is >= 2 and <= MaxGridSize && file.Length == HeaderBytes + (long)n * n * 2;
    }

    private async Task<byte[]> BuildAsync(double lat0, double lon0, double radiusKm, CancellationToken ct)
    {
        const double Rad = Math.PI / 180;
        double phi1 = lat0 * Rad, sinPhi1 = Math.Sin(phi1), cosPhi1 = Math.Cos(phi1);

        double cellKm = Math.Max(TargetCellKm, 2 * radiusKm / (MaxGridSize - 1));
        int n = (int)Math.Round(2 * radiusKm / cellKm) + 1;
        cellKm = 2 * radiusKm / (n - 1);

        // The tile zoom whose pixels are at least as fine as the grid's cells.
        int zoom = Math.Clamp((int)Math.Ceiling(Math.Log2(156543.03 * cosPhi1 / (cellKm * 1000))), 0, MaxTileZoom);
        int tilesPerSide = 1 << zoom;
        double worldPixels = 256.0 * tilesPerSide;

        // Where a grid point falls in the world-wide pixel grid at that zoom (pixel centres at +0.5).
        (double X, double Y) Locate(int row, int col)
        {
            double x = -radiusKm + cellKm * col;     // km east of the radar
            double y = -radiusKm + cellKm * row;     // km north
            // Point at that distance and bearing — the inverse of the maths used for aircraft.
            double delta = Math.Sqrt(x * x + y * y) / EarthRadiusKm, theta = Math.Atan2(x, y);
            double sinDelta = Math.Sin(delta), cosDelta = Math.Cos(delta);
            double sinPhi2 = sinPhi1 * cosDelta + cosPhi1 * sinDelta * Math.Cos(theta);
            double phi2 = Math.Asin(sinPhi2);
            double lon = lon0 + Math.Atan2(Math.Sin(theta) * sinDelta * cosPhi1, cosDelta - sinPhi1 * sinPhi2) / Rad;
            phi2 = Math.Clamp(phi2, -85 * Rad, 85 * Rad);                  // web-mercator limit
            return (((lon + 540) % 360) / 360 * worldPixels - 0.5,
                    (1 - Math.Log(Math.Tan(phi2) + 1 / Math.Cos(phi2)) / Math.PI) / 2 * worldPixels - 0.5);
        }

        (int X, int Y) TileOf(int gx, int gy)
        {
            int tx = (gx >> 8) % tilesPerSide;
            if (tx < 0) tx += tilesPerSide;
            return (tx, Math.Clamp(gy >> 8, 0, tilesPerSide - 1));
        }

        // Pass 1: which tiles are needed.
        var needed = new ConcurrentDictionary<(int X, int Y), byte>();
        Parallel.For(0, n, row =>
        {
            (int, int) last = (-1, -1);
            for (int col = 0; col < n; col++)
            {
                var (fx, fy) = Locate(row, col);
                int gx = (int)Math.Floor(fx), gy = (int)Math.Floor(fy);
                for (int d = 0; d < 4; d++)
                {
                    var t = TileOf(gx + (d & 1), gy + (d >> 1));
                    if (t == last) continue;
                    last = t;
                    needed.TryAdd(t, 0);
                }
            }
        });

        // Download and decode them, a few at a time.
        var tiles = new ConcurrentDictionary<(int X, int Y), short[]>();
        using var slots = new SemaphoreSlim(8);
        await Task.WhenAll(needed.Keys.Select(async t =>
        {
            await slots.WaitAsync(ct);
            try
            {
                string url = string.Format(CultureInfo.InvariantCulture, TileUrl, zoom, t.X, t.Y);
                tiles[t] = DecodeTerrarium(await http.GetByteArrayAsync(url, ct));
            }
            finally { slots.Release(); }
        }));

        // Pass 2: sample every grid point (bilinear between the four nearest tile pixels).
        var file = new byte[HeaderBytes + n * n * 2];
        BinaryPrimitives.WriteInt32LittleEndian(file, n);
        BinaryPrimitives.WriteDoubleLittleEndian(file.AsSpan(8), radiusKm);
        Parallel.For(0, n, row =>
        {
            var samples = new short[n];
            for (int col = 0; col < n; col++)
            {
                var (fx, fy) = Locate(row, col);
                int gx = (int)Math.Floor(fx), gy = (int)Math.Floor(fy);
                double ax = fx - gx, ay = fy - gy;
                double Pixel(int px, int py) => tiles[TileOf(px, py)][(py & 255) * 256 + (px & 255)];
                double top = Pixel(gx, gy) * (1 - ax) + Pixel(gx + 1, gy) * ax;
                double bottom = Pixel(gx, gy + 1) * (1 - ax) + Pixel(gx + 1, gy + 1) * ax;
                samples[col] = (short)Math.Round(top * (1 - ay) + bottom * ay);
            }
            if (!BitConverter.IsLittleEndian)
                for (int col = 0; col < n; col++) samples[col] = BinaryPrimitives.ReverseEndianness(samples[col]);
            MemoryMarshal.AsBytes(samples.AsSpan()).CopyTo(file.AsSpan(HeaderBytes + row * n * 2));
        });
        return file;
    }

    /// <summary>
    /// Decodes a 256×256 terrarium tile to whole metres: elevation = R·256 + G + B/256 − 32768.
    /// Handles the PNG flavour these tiles use (8-bit RGB or RGBA, not interlaced).
    /// </summary>
    private static short[] DecodeTerrarium(byte[] png)
    {
        ReadOnlySpan<byte> signature = [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A];
        if (png.Length < 33 || !png.AsSpan(0, 8).SequenceEqual(signature))
            throw new InvalidDataException("terrain tile is not a PNG");

        int width = 0, height = 0, bytesPerPixel = 0;
        using var compressed = new MemoryStream();
        for (int pos = 8; pos + 12 <= png.Length; )
        {
            int length = BinaryPrimitives.ReadInt32BigEndian(png.AsSpan(pos));
            string type = System.Text.Encoding.ASCII.GetString(png, pos + 4, 4);
            if (length < 0 || pos + 12 + length > png.Length) throw new InvalidDataException("terrain tile is truncated");
            var body = png.AsSpan(pos + 8, length);
            if (type == "IHDR")
            {
                width = BinaryPrimitives.ReadInt32BigEndian(body);
                height = BinaryPrimitives.ReadInt32BigEndian(body[4..]);
                byte depth = body[8], colour = body[9], interlace = body[12];
                bytesPerPixel = colour == 2 ? 3 : colour == 6 ? 4 : 0;
                if (width != 256 || height != 256 || depth != 8 || bytesPerPixel == 0 || interlace != 0)
                    throw new InvalidDataException("terrain tile is in an unsupported PNG format");
            }
            else if (type == "IDAT") compressed.Write(body);
            else if (type == "IEND") break;
            pos += 12 + length;
        }
        if (bytesPerPixel == 0) throw new InvalidDataException("terrain tile has no header");

        int stride = width * bytesPerPixel;
        var raw = new byte[height * (stride + 1)];
        compressed.Position = 0;
        using (var z = new ZLibStream(compressed, CompressionMode.Decompress))
            z.ReadExactly(raw);

        // Undo PNG's per-row prediction filters, then convert each pixel.
        var result = new short[width * height];
        var prev = new byte[stride];
        var line = new byte[stride];
        for (int y = 0; y < height; y++)
        {
            int start = y * (stride + 1);
            byte filter = raw[start];
            Array.Copy(raw, start + 1, line, 0, stride);
            for (int x = 0; x < stride; x++)
            {
                int a = x >= bytesPerPixel ? line[x - bytesPerPixel] : 0;   // left
                int b = prev[x];                                            // above
                int c = x >= bytesPerPixel ? prev[x - bytesPerPixel] : 0;   // above-left
                int predicted = filter switch
                {
                    0 => 0,
                    1 => a,
                    2 => b,
                    3 => (a + b) >> 1,
                    4 => Paeth(a, b, c),
                    _ => throw new InvalidDataException("terrain tile uses an unknown PNG filter"),
                };
                line[x] = (byte)(line[x] + predicted);
            }
            for (int x = 0; x < width; x++)
            {
                int o = x * bytesPerPixel;
                result[y * width + x] = (short)Math.Clamp(MathF.Round(line[o] * 256f + line[o + 1] + line[o + 2] / 256f - 32768f), short.MinValue, short.MaxValue);
            }
            (prev, line) = (line, prev);
        }
        return result;

        static int Paeth(int a, int b, int c)
        {
            int pa = Math.Abs(b - c), pb = Math.Abs(a - c), pc = Math.Abs(a + b - 2 * c);
            return pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
        }
    }
}
