"""Ground elevation as a square grid centred on the radar.

Built from the open "Terrain Tiles" dataset on AWS (Mapzen terrarium PNG tiles; worldwide,
no API key). The grid has one sample every 100 m, coarser only if that would exceed
MAX_GRID_SIZE per side. For a 100-mile radius that is about 3,220 x 3,220 samples from
roughly 450 tiles, so it is built once, stored as a compact binary file and reused: the
ground doesn't change, so a stored copy is kept for a year.

The file, little-endian: int32 size N, int32 reserved, float64 half-width in km, then N x N
int16 elevations in metres (sea is negative), row by row from south to north, each row west
to east, covering the square from -half-width to +half-width km.
"""

import asyncio
import io
import math
import struct

import httpx
import numpy as np
from PIL import Image

from . import geo
from .config import Settings
from .store import FETCH_ERRORS, UpstreamError, data_dir, is_fresh

TARGET_CELL_KM = 0.1
MAX_GRID_SIZE = 4097
TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{zoom}/{x}/{y}.png"
MAX_TILE_ZOOM = 15          # the finest level the tile set has
LIFETIME_DAYS = 365
HEADER = struct.Struct("<iid")
ROWS_AT_A_TIME = 256        # keeps the working arrays to a few tens of megabytes


class Terrain:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._settings, self._http = settings, http
        self._lock = asyncio.Lock()
        self._key: str | None = None
        self._file: bytes | None = None

    async def grid(self) -> bytes:
        lat, lon = self._settings.location.latitude, self._settings.location.longitude
        radius = self._settings.radar.radius_km
        key = geo.area_key(lat, lon, radius)
        async with self._lock:
            if self._key == key and self._file is not None:
                return self._file

            path = data_dir() / f"terrain_100m_{key}.bin"
            stored = path.read_bytes() if path.exists() else None
            if stored is not None and not _is_valid(stored):
                stored = None
            if stored is not None and is_fresh(path, LIFETIME_DAYS):
                self._key, self._file = key, stored
                return stored

            try:
                fresh = await _Build(lat, lon, radius).run(self._http)
            except FETCH_ERRORS:
                if stored is None:
                    raise
                return stored       # out of date, but far better than nothing; retried next time

            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(fresh)
            self._key, self._file = key, fresh
            return fresh


def _is_valid(file: bytes) -> bool:
    if len(file) < HEADER.size:
        return False
    n = HEADER.unpack_from(file)[0]
    return 2 <= n <= MAX_GRID_SIZE and len(file) == HEADER.size + n * n * 2


def decode_terrarium(png: bytes) -> np.ndarray:
    """A 256 x 256 terrarium tile as whole metres: elevation = R*256 + G + B/256 - 32768."""
    image = Image.open(io.BytesIO(png))
    if image.size != (256, 256):
        raise UpstreamError("terrain tile is not the expected size")
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    metres = rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768
    return np.clip(np.rint(metres), -32768, 32767).astype(np.int16)


class _Build:
    """One grid build: work out which tiles are needed, download them, sample every grid point."""

    def __init__(self, lat0: float, lon0: float, radius_km: float):
        self.lat0, self.lon0, self.radius = lat0, lon0, radius_km
        cell = max(TARGET_CELL_KM, 2 * radius_km / (MAX_GRID_SIZE - 1))
        self.n = round(2 * radius_km / cell) + 1
        self.cell = 2 * radius_km / (self.n - 1)
        # The tile zoom whose pixels are at least as fine as the grid's cells.
        zoom = math.ceil(math.log2(156543.03 * math.cos(math.radians(lat0)) / (self.cell * 1000)))
        self.zoom = min(MAX_TILE_ZOOM, max(0, zoom))
        self.tiles_per_side = 1 << self.zoom

    def _locate(self, first_row: int, last_row: int) -> tuple[np.ndarray, np.ndarray]:
        """Where a block of grid rows falls in the world-wide pixel grid at this zoom (pixel centres at +0.5)."""
        x = -self.radius + self.cell * np.arange(self.n)                              # km east of the radar
        y = (-self.radius + self.cell * np.arange(first_row, last_row))[:, None]      # km north
        # The point at that distance and bearing: the inverse of the maths used for aircraft.
        delta, theta = np.hypot(x, y) / geo.EARTH_RADIUS_KM, np.arctan2(x, y)
        phi1 = math.radians(self.lat0)
        sin_phi2 = math.sin(phi1) * np.cos(delta) + math.cos(phi1) * np.sin(delta) * np.cos(theta)
        phi2 = np.arcsin(sin_phi2)
        lon = self.lon0 + np.degrees(np.arctan2(np.sin(theta) * np.sin(delta) * math.cos(phi1),
                                                np.cos(delta) - math.sin(phi1) * sin_phi2))
        phi2 = np.clip(phi2, math.radians(-85), math.radians(85))                     # web-mercator limit
        world_pixels = 256.0 * self.tiles_per_side
        return (((lon + 540) % 360) / 360 * world_pixels - 0.5,
                (1 - np.log(np.tan(phi2) + 1 / np.cos(phi2)) / math.pi) / 2 * world_pixels - 0.5)

    def _blocks(self):
        for first in range(0, self.n, ROWS_AT_A_TIME):
            fx, fy = self._locate(first, min(self.n, first + ROWS_AT_A_TIME))
            gx, gy = np.floor(fx).astype(np.int64), np.floor(fy).astype(np.int64)
            yield first, fx - gx, fy - gy, gx, gy

    def _tile_row(self, pixel_y: np.ndarray) -> np.ndarray:
        return np.clip(pixel_y >> 8, 0, self.tiles_per_side - 1)

    def _needed(self) -> set[tuple[int, int]]:
        """Tile (column, row) pairs under any grid point. Columns are not wrapped, so they stay contiguous at ±180°."""
        keys = set()
        for _, _, _, gx, gy in self._blocks():
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                keys.update(np.unique(((gx + dx) >> 8) * 65536 + self._tile_row(gy + dy)).tolist())
        return {(key >> 16, key & 65535) for key in keys}

    def _sample(self, mosaic: np.ndarray, first_column: int, first_row: int) -> bytes:
        """Every grid point, bilinear between the four nearest tile pixels."""
        grid = np.empty((self.n, self.n), dtype="<i2")
        for first, ax, ay, gx, gy in self._blocks():
            def pixel(px: np.ndarray, py: np.ndarray) -> np.ndarray:
                return mosaic[(self._tile_row(py) - first_row) * 256 + (py & 255),
                              ((px >> 8) - first_column) * 256 + (px & 255)].astype(np.float64)
            top = pixel(gx, gy) * (1 - ax) + pixel(gx + 1, gy) * ax
            bottom = pixel(gx, gy + 1) * (1 - ax) + pixel(gx + 1, gy + 1) * ax
            grid[first:first + len(gx)] = np.rint(top * (1 - ay) + bottom * ay)
        return HEADER.pack(self.n, 0, self.radius) + grid.tobytes()

    async def run(self, http: httpx.AsyncClient) -> bytes:
        needed = await asyncio.to_thread(self._needed)
        columns, rows = [c for c, _ in needed], [r for _, r in needed]
        first_column, first_row = min(columns), min(rows)
        mosaic = np.zeros(((max(rows) - first_row + 1) * 256, (max(columns) - first_column + 1) * 256), dtype=np.int16)

        slots = asyncio.Semaphore(8)        # a few downloads at a time

        async def fetch(column: int, row: int) -> None:
            async with slots:
                url = TILE_URL.format(zoom=self.zoom, x=column % self.tiles_per_side, y=row)
                response = await http.get(url)
                response.raise_for_status()
                top, left = (row - first_row) * 256, (column - first_column) * 256
                mosaic[top:top + 256, left:left + 256] = decode_terrarium(response.content)

        tasks = [asyncio.create_task(fetch(column, row)) for column, row in needed]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            raise
        return await asyncio.to_thread(self._sample, mosaic, first_column, first_row)
