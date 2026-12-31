"""The web application: the page's files plus the handful of endpoints it calls."""

import json
import math
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import airports, config
from .airspace import Airspace
from .config import Settings
from .geo import KM_PER_MILE
from .mapdata import MapData
from .radar import Radar
from .store import FETCH_ERRORS
from .terrain import Terrain

WEB = Path(__file__).parent / "web"


def _why(error: Exception) -> str:
    """A short reason for the page to show. Never a file path, and never anything secret."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, httpx.TimeoutException):
        return "the request timed out"
    if isinstance(error, httpx.HTTPError):
        return "the data service couldn't be reached"
    if isinstance(error, OSError):
        return "the data couldn't be read or stored"
    return str(error) or "unexpected response"


def _failed(what: str, error: Exception) -> JSONResponse:
    return JSONResponse({"error": f"{what} ({_why(error)})"}, status_code=502)


def _bad(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def create_app(settings: Settings, allowed_hosts: list[str], authority_der: bytes | None = None) -> FastAPI:
    app = FastAPI(title="blip", docs_url=None, redoc_url=None, openapi_url=None)
    # Only answer requests addressed to this machine's own names, which stops a page on another
    # site from reaching the server by pointing a host name of its own at it (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    radar = Radar(settings)
    services: dict = {}

    def service(kind):
        """Created on first use (inside the running event loop) and kept, so their caches survive between requests."""
        if "http" not in services:
            services["http"] = httpx.AsyncClient(timeout=60, follow_redirects=True)
        if kind not in services:
            services[kind] = kind(settings, services["http"])
        return services[kind]

    @app.get("/api/state")
    async def state(force: bool = False):
        return await radar.state(force)

    @app.get("/api/airspace")
    async def airspace():
        try:
            return {"volumes": await service(Airspace).volumes()}
        except FETCH_ERRORS as error:
            return _failed("Couldn't load FAA airspace data", error)

    @app.get("/api/map")
    async def map_layers():
        try:
            return await service(MapData).layers()
        except FETCH_ERRORS as error:
            return _failed("Couldn't load map data", error)

    @app.get("/api/terrain")
    async def terrain():
        try:
            return Response(await service(Terrain).grid(), media_type="application/octet-stream")
        except FETCH_ERRORS as error:
            return _failed("Couldn't load terrain data", error)

    @app.get("/api/airport")
    async def airport(code: str = ""):
        try:
            service(Airspace)       # makes sure the shared HTTP client exists
            found = await airports.find(services["http"], code)
        except FETCH_ERRORS as error:
            return _failed("Couldn't look up the airport", error)
        return found or _bad("No US airport found with that code.", 404)

    @app.post("/api/config")
    async def save_config(request: Request):
        # JSON only. A page on another site can post forms or plain text here without asking,
        # but not JSON, so this is what keeps other sites from changing the settings.
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return _bad("Send the settings as application/json.", 415)
        try:
            update = json.loads(await request.body())
        except ValueError:
            return _bad("The settings weren't valid JSON.")
        if not isinstance(update, dict):
            return _bad("The settings weren't valid JSON.")

        name, lat, lon, radius = (update.get(k) for k in ("name", "latitude", "longitude", "radiusKm"))
        if not (_finite(lat) and _finite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            return _bad("Latitude must be -90..90 and longitude -180..180.")
        if not (_finite(radius) and 2 * KM_PER_MILE - 0.01 <= radius <= 300 * KM_PER_MILE + 0.01):
            return _bad("Radius must be between 2 and 300 miles.")
        if name is not None and not isinstance(name, str):
            return _bad("The name must be text.")

        settings.location.name = (name or "").strip()[:80] or "Home"
        settings.location.latitude, settings.location.longitude = float(lat), float(lon)
        settings.radar.radius_km = float(radius)
        try:
            config.save_location(settings)
        except OSError:
            return _bad("Couldn't save the settings file.", 500)
        radar.invalidate()
        return {"ok": True}

    if authority_der is not None:
        # The public half of the local certificate authority, for devices to install and trust.
        @app.get("/ca.crt")
        async def authority():
            return Response(authority_der, media_type="application/x-x509-ca-cert",
                            headers={"Content-Disposition": 'attachment; filename="blip-local-authority.crt"'})

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
