"""The ground map: state lines and coastline, freeways, and cities.

All from Esri's open US layers (no API key), trimmed to the area around the radar:

    boundaries   lines of [lon, lat] points
    roads        {class, number, line}; class I = interstate, U = US highway, S = state route
    cities       {name, state, population, lon, lat}, largest first

This data is effectively static, so stored copies are kept for a year.
"""

import asyncio

import httpx

from . import arcgis, geo
from .config import Settings
from .store import stored_list

ESRI = "https://services.arcgis.com/P3ePLMYs2RVChkJx/arcgis/rest/services/"
MAX_CITIES = 150
LIFETIME_DAYS = 365


class MapData:
    def __init__(self, settings: Settings, http: httpx.AsyncClient):
        self._settings, self._http = settings, http
        self._lock = asyncio.Lock()
        self._key: str | None = None
        self._data: dict | None = None

    async def layers(self) -> dict:
        lat, lon = self._settings.location.latitude, self._settings.location.longitude
        radius = self._settings.radar.radius_km
        key = geo.area_key(lat, lon, radius)
        async with self._lock:
            if self._key == key and self._data is not None:
                return self._data

            box = geo.bounding_box(lat, lon, radius)
            simplify = radius / 1000 / 111.0      # about 1/1000 of the radius: fine enough to zoom in several times

            def near(point: list[float]) -> bool:
                return geo.distance_km(lat, lon, point[1], point[0]) <= radius * 1.15

            async def boundaries() -> list:
                features = await arcgis.query(self._http, ESRI + "USA_Census_States/FeatureServer/0",
                                              "1=1", "STATE_ABBR", box, simplify)
                return [run for feature in features for polygon in arcgis.polygons(feature) for ring in polygon
                        if len(ring) >= 6               # drop specks: tiny islands reduced to a triangle or two
                        for run in _trim(ring, near)]

            async def roads() -> list:
                features = await arcgis.query(self._http, ESRI + "USA_Freeway_System/FeatureServer/1",
                                              "1=1", "CLASS,NUMBER", box, simplify)
                result = []
                for feature in features:
                    p = feature.get("properties") or {}
                    cls, number = arcgis.text(p, "CLASS"), arcgis.text(p, "NUMBER")
                    result += [{"class": cls, "number": number, "line": run}
                               for line in arcgis.lines(feature) for run in _trim(line, near)]
                return result

            async def cities() -> list:
                features = await arcgis.query(self._http, ESRI + "USA_Major_Cities_/FeatureServer/0",
                                              "1=1", "NAME,STATE_ABBR,POPULATION", box)
                result = []
                for feature in features:
                    geometry, p = feature.get("geometry"), feature.get("properties") or {}
                    if not isinstance(geometry, dict):
                        continue
                    x, y = geometry["coordinates"][0], geometry["coordinates"][1]
                    population = p.get("POPULATION")
                    city = {"name": arcgis.text(p, "NAME"), "state": arcgis.text(p, "STATE_ABBR"),
                            "population": int(population) if isinstance(population, (int, float)) else 0,
                            "lon": round(float(x), 4), "lat": round(float(y), 4)}
                    if geo.distance_km(lat, lon, city["lat"], city["lon"]) <= radius:
                        result.append(city)
                result.sort(key=lambda c: -c["population"])
                return result[:MAX_CITIES]

            b, current_b = await stored_list(f"boundaries_v2_{key}.json", LIFETIME_DAYS, boundaries)
            r, current_r = await stored_list(f"roads_v2_{key}.json", LIFETIME_DAYS, roads)
            c, current_c = await stored_list(f"cities_{key}.json", LIFETIME_DAYS, cities)
            data = {"boundaries": b, "roads": r, "cities": c}
            if current_b and current_r and current_c:    # out-of-date fallbacks aren't remembered
                self._key, self._data = key, data
            return data


def _trim(line: list, near) -> list[list]:
    """Splits a line into the stretches that pass near the radar's circle."""
    runs, run = [], []
    for point in line:
        if near(point):
            run.append(point)
        else:
            if len(run) >= 2:
                runs.append(run)
            run = []
    if len(run) >= 2:
        runs.append(run)
    return runs
