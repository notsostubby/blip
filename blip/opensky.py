"""OpenSky Network client: the aircraft within the radar's radius.

Ported from squawk's OpenSkyService. Uses an OAuth2 client-credentials token when
credentials are configured and anonymous access otherwise.
"""

import time
from dataclasses import dataclass

import httpx

from . import geo
from .config import Settings

STATES_URL = "https://opensky-network.org/api/states/all"


@dataclass
class Aircraft:
    icao24: str
    callsign: str | None
    country: str | None
    longitude: float
    latitude: float
    baro_altitude: float | None     # metres
    geo_altitude: float | None      # metres
    velocity: float | None          # m/s
    true_track: float | None        # degrees, 0 = north, clockwise
    vertical_rate: float | None     # m/s, positive = climbing
    squawk: str | None
    distance_km: float = 0.0
    bearing_deg: float = 0.0

    @property
    def display_callsign(self) -> str:
        return self.callsign.strip() if self.callsign and self.callsign.strip() else self.icao24.upper()


def _text(row: list, i: int) -> str | None:
    return row[i] if len(row) > i and isinstance(row[i], str) else None


def _number(row: list, i: int) -> float | None:
    value = row[i] if len(row) > i else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


class OpenSky:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._http = httpx.AsyncClient(timeout=15)
        self._token: str | None = None
        self._token_expires = 0.0

    async def nearby(self) -> list[Aircraft]:
        """Airborne aircraft within the radius, nearest first."""
        await self._ensure_token()
        location, radius = self._settings.location, self._settings.radar.radius_km
        min_lat, max_lat, min_lon, max_lon = geo.bounding_box(location.latitude, location.longitude, radius)

        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        response = await self._http.get(STATES_URL, headers=headers, params={
            "lamin": f"{min_lat:.6f}", "lomin": f"{min_lon:.6f}", "lamax": f"{max_lat:.6f}", "lomax": f"{max_lon:.6f}"})
        response.raise_for_status()
        body = response.json()
        states = body.get("states") if isinstance(body, dict) else None

        result = []
        for row in states or []:
            # A state vector is a plain list; see https://openskynetwork.github.io/opensky-api/rest.html
            if not isinstance(row, list) or len(row) < 9:
                continue
            lon, lat = _number(row, 5), _number(row, 6)
            if lon is None or lat is None or row[8] is True:      # no position, or on the ground
                continue
            callsign = _text(row, 1)
            aircraft = Aircraft(
                icao24=_text(row, 0) or "", callsign=callsign.strip() if callsign else None, country=_text(row, 2),
                longitude=lon, latitude=lat, baro_altitude=_number(row, 7), geo_altitude=_number(row, 13),
                velocity=_number(row, 9), true_track=_number(row, 10), vertical_rate=_number(row, 11),
                squawk=_text(row, 14))
            aircraft.distance_km = geo.distance_km(location.latitude, location.longitude, lat, lon)
            if aircraft.distance_km > radius:
                continue
            aircraft.bearing_deg = geo.bearing_deg(location.latitude, location.longitude, lat, lon)
            result.append(aircraft)
        result.sort(key=lambda a: a.distance_km)
        return result

    async def _ensure_token(self) -> None:
        credentials = self._settings.opensky
        if not credentials.client_id or not credentials.client_secret:
            return                                  # anonymous access
        if self._token and time.time() < self._token_expires:
            return
        try:
            response = await self._http.post(credentials.token_url, data={
                "grant_type": "client_credentials",
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret})
            if not response.is_success:
                return
            body = response.json()
            token = body.get("access_token") if isinstance(body, dict) else None
            if not isinstance(token, str) or not token:
                return
            self._token = token
            expires_in = body.get("expires_in")
            # renew a minute before it runs out
            self._token_expires = time.time() + max(0, (expires_in if isinstance(expires_in, (int, float)) else 0) - 60)
        except (httpx.HTTPError, ValueError):
            self._token = None                      # carry on anonymously
