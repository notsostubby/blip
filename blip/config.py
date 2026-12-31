"""Settings: where the radar is, how far it looks, and the optional OpenSky credentials.

Read from, in rising priority: built-in defaults (KRDU, 100 miles), the terminal squawk's
config file (credentials only), blip's own config file, BLIP_ environment variables
(credentials only) and command-line options. Only blip's own file is ever written.
"""

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .geo import KM_PER_MILE
from .store import config_dir

DEFAULT_TOKEN_URL = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"


@dataclass
class OpenSky:
    client_id: str = ""
    client_secret: str = ""
    token_url: str = DEFAULT_TOKEN_URL


@dataclass
class Location:
    name: str = "KRDU"
    latitude: float = 35.8776
    longitude: float = -78.7875


@dataclass
class Radar:
    radius_km: float = 100 * KM_PER_MILE
    refresh_seconds: int = 30


@dataclass
class Settings:
    opensky: OpenSky = field(default_factory=OpenSky)
    location: Location = field(default_factory=Location)
    radar: Radar = field(default_factory=Radar)
    port: int = 5757


def config_path() -> Path:
    return config_dir() / "config.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _get(section: dict, name: str):
    """Looks a setting up without caring about capitalisation, as the file format never has."""
    for key, value in section.items():
        if key.lower() == name.lower():
            return value
    return None


def _section(data: dict, name: str) -> dict:
    value = _get(data, name)
    return value if isinstance(value, dict) else {}


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _apply_opensky(target: OpenSky, section: dict) -> None:
    for attribute, name in (("client_id", "ClientId"), ("client_secret", "ClientSecret"), ("token_url", "TokenUrl")):
        value = _get(section, name)
        if isinstance(value, str) and value:
            setattr(target, attribute, value)


def load(lat: float | None = None, lon: float | None = None,
         radius_miles: float | None = None, port: int | None = None) -> Settings:
    settings = Settings()
    own = _read(config_path())

    _apply_opensky(settings.opensky, _section(_read(config_dir("squawk") / "config.json"), "OpenSky"))
    _apply_opensky(settings.opensky, _section(own, "OpenSky"))
    # BLIP_OpenSky__ClientId, BLIP_OpenSky__ClientSecret, BLIP_OpenSky__TokenUrl
    env = {key.lower()[len("blip_opensky__"):]: value for key, value in os.environ.items()
           if key.lower().startswith("blip_opensky__")}
    _apply_opensky(settings.opensky, env)

    location, radar = _section(own, "Location"), _section(own, "Radar")
    if isinstance(_get(location, "Name"), str):
        settings.location.name = _get(location, "Name")
    for attribute, source, name in (("latitude", location, "Latitude"), ("longitude", location, "Longitude")):
        if (value := _number(_get(source, name))) is not None:
            setattr(settings.location, attribute, value)
    if (value := _number(_get(radar, "RadiusKm"))) is not None:
        settings.radar.radius_km = value
    if (value := _number(_get(radar, "RefreshSeconds"))) is not None:
        settings.radar.refresh_seconds = int(value)
    if (value := _number(_get(own, "Port"))) is not None:
        settings.port = int(value)

    if lat is not None:
        settings.location.latitude = lat
    if lon is not None:
        settings.location.longitude = lon
    if radius_miles is not None and radius_miles > 0:
        settings.radar.radius_km = radius_miles * KM_PER_MILE
    if port is not None:
        settings.port = port
    return settings


def save_location(settings: Settings) -> None:
    """Rewrites only the location and range; anything else in the file (credentials, a port) is kept."""
    path = config_path()
    data = {key: value for key, value in _read(path).items() if key.lower() not in ("location", "radar")}
    data["Location"] = {"Latitude": settings.location.latitude, "Longitude": settings.location.longitude,
                        "Name": settings.location.name}
    data["Radar"] = {"RadiusKm": settings.radar.radius_km, "RefreshSeconds": settings.radar.refresh_seconds}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)          # the file may hold credentials, so keep it private to this user
