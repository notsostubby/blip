"""The latest OpenSky snapshot, and the state the page polls.

OpenSky is only asked when a browser asks and the snapshot is older than the refresh
interval, so a closed tab costs no API quota however long the server runs.
"""

import asyncio
import time

import httpx

from .config import Settings
from .opensky import Aircraft, OpenSky


class Radar:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._lock = asyncio.Lock()
        self._opensky: OpenSky | None = None      # kept, so its token is reused between refreshes
        self._aircraft: list[Aircraft] = []
        self._fetched_at = 0.0                    # last successful fetch (0 = never)
        self._attempted_at = 0.0                  # last attempt, successful or not
        self._error: str | None = None

    def invalidate(self) -> None:
        """Forget the snapshot, after the location or radius changed."""
        self._aircraft = []
        self._fetched_at = self._attempted_at = 0.0
        self._error = None

    async def state(self, force: bool = False) -> dict:
        location, radar = self._settings.location, self._settings.radar
        configured = location.latitude != 0.0 or location.longitude != 0.0
        refresh = max(10, radar.refresh_seconds)

        if configured:
            async with self._lock:
                since_attempt = time.time() - self._attempted_at
                if since_attempt >= refresh or (force and since_attempt >= 5):
                    self._attempted_at = time.time()
                    try:
                        self._opensky = self._opensky or OpenSky(self._settings)
                        self._aircraft = await self._opensky.nearby()
                        self._fetched_at = time.time()
                        self._error = None
                    except httpx.HTTPStatusError as error:
                        status = error.response.status_code
                        self._error = ("OpenSky rate limit reached — showing the last data received." if status == 429
                                       else f"Couldn't reach OpenSky (HTTP {status})")
                    except (httpx.HTTPError, ValueError) as error:
                        self._error = f"Couldn't reach OpenSky ({type(error).__name__})"

        now = time.time()
        return {
            "configured": configured,
            "location": {"name": location.name, "latitude": location.latitude, "longitude": location.longitude},
            "radiusKm": radar.radius_km,
            "refreshSeconds": refresh,
            "authenticated": bool(self._settings.opensky.client_id),
            "hasData": self._fetched_at > 0,
            "ageSeconds": now - self._fetched_at if self._fetched_at else 0,
            "nextInSeconds": max(0, refresh - (now - self._attempted_at)),
            "error": self._error,
            # Everything within the ground radius, at any altitude.
            "aircraft": [_as_json(a) for a in self._aircraft],
        }


def _as_json(a: Aircraft) -> dict:
    altitude = a.geo_altitude if a.geo_altitude is not None else a.baro_altitude
    return {
        "id": a.icao24,
        "callsign": a.display_callsign,
        "country": a.country,
        "distanceKm": a.distance_km,
        "bearing": a.bearing_deg,
        "altKm": max(0.0, (altitude or 0.0) / 1000.0),
        "altKnown": altitude is not None,
        "speed": a.velocity,            # m/s
        "track": a.true_track,          # degrees, 0 = north, clockwise
        "vrate": a.vertical_rate,       # m/s
        "squawk": a.squawk.strip() if a.squawk and a.squawk.strip() else None,
    }
