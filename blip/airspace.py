"""Airspace from the FAA's open data (US only, no API key).

Class B/C/D/E comes from "Class_Airspace"; restricted, prohibited, warning, MOA and alert
areas from "Special_Use_Airspace". Each volume is a flat outline with a floor and a ceiling:

    name, ident, class, type, lowerFt, lowerAgl, upperFt, upperAgl, rings

class is B, C, D or E, or R, P, W, MOA or ALERT for special-use airspace. upperFt is None
where no ceiling is charted. rings[ring][point] = [lon, lat]; the first ring is the outline
and the rest are holes.

The FAA revises this data on a 28-day cycle, so a stored copy is refreshed once it is older
than that, and kept in use if the refresh fails.
"""

import asyncio

import httpx

from . import arcgis, geo
from .config import Settings
from .store import stored_list

FAA = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/"
ALTITUDE_FIELDS = "UPPER_VAL,UPPER_UOM,UPPER_CODE,LOWER_VAL,LOWER_UOM,LOWER_CODE"
SIMPLIFY_DEGREES = 0.002        # about 200 m: plenty at this scale
LIFETIME_DAYS = 28
SPECIAL_USE = {"R": "Restricted", "P": "Prohibited", "W": "Warning", "MOA": "Military operations area", "A": "Alert"}


class Airspace:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._settings, self._http = settings, http
        self._lock = asyncio.Lock()
        self._key: str | None = None
        self._volumes: list | None = None

    async def volumes(self) -> list[dict]:
        location, radius = self._settings.location, self._settings.radar.radius_km
        key = geo.area_key(location.latitude, location.longitude, radius)
        async with self._lock:
            if self._key == key and self._volumes is not None:
                return self._volumes
            data, current = await stored_list(f"airspace_v2_{key}.json", LIFETIME_DAYS,
                                              lambda: self._fetch(location.latitude, location.longitude, radius))
            if current:      # an out-of-date fallback isn't remembered, so the next page load tries again
                self._key, self._volumes = key, data
            return data

    async def _fetch(self, lat: float, lon: float, radius_km: float) -> list[dict]:
        box = geo.bounding_box(lat, lon, radius_km)
        result = []

        classes = await arcgis.query(self._http, FAA + "Class_Airspace/FeatureServer/0", "CLASS IN ('B','C','D','E')",
                                     "IDENT,NAME,CLASS,LOCAL_TYPE," + ALTITUDE_FIELDS, box, SIMPLIFY_DEGREES)
        for feature in classes:
            p = feature.get("properties") or {}
            result += _volumes(feature, _string(p, "CLASS") or "", _string(p, "LOCAL_TYPE") or "")

        special = await arcgis.query(self._http, FAA + "Special_Use_Airspace/FeatureServer/0",
                                     "TYPE_CODE IN ('R','P','W','MOA','A')", "NAME,TYPE_CODE," + ALTITUDE_FIELDS,
                                     box, SIMPLIFY_DEGREES)
        for feature in special:
            code = _string(feature.get("properties") or {}, "TYPE_CODE") or ""
            # "A" (alert area) would read as Class A, so it is renamed
            result += _volumes(feature, "ALERT" if code == "A" else code, SPECIAL_USE.get(code, ""))
        return result


def _string(properties: dict, name: str) -> str | None:
    value = properties.get(name)
    return value if isinstance(value, str) else None


def _number(properties: dict, name: str) -> float | None:
    """The two datasets disagree on types: numbers in one, numeric strings in the other."""
    value = properties.get(name)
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


def _altitude(properties: dict, prefix: str) -> tuple[float | None, bool]:
    """Feet, and whether that is above ground level.

    Altitudes come as a value + unit (FT or FL) + reference (MSL, SFC = above ground, STD).
    Negative sentinel values (-9998) mean "not specified".
    """
    value = _number(properties, prefix + "_VAL")
    if value is None or value < 0:
        return None, False
    if _string(properties, prefix + "_UOM") == "FL":
        value *= 100
    return value, _string(properties, prefix + "_CODE") == "SFC"


def _volumes(feature: dict, cls: str, kind: str) -> list[dict]:
    properties = feature.get("properties") or {}
    lower, lower_agl = _altitude(properties, "LOWER")
    upper, upper_agl = _altitude(properties, "UPPER")
    result = []
    for polygon in arcgis.polygons(feature):
        rings = [ring for ring in polygon if len(ring) >= 4]
        if rings:
            result.append({"name": _string(properties, "NAME") or "", "ident": _string(properties, "IDENT"),
                           "class": cls, "type": kind, "lowerFt": lower or 0, "lowerAgl": lower_agl,
                           "upperFt": upper, "upperAgl": upper_agl, "rings": rings})
    return result
