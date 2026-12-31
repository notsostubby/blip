"""Minimal client for ArcGIS feature-service queries: bounding box in, GeoJSON features out."""

import httpx

from .store import UpstreamError

Box = tuple[float, float, float, float]      # min_lat, max_lat, min_lon, max_lon


def _num(v: float) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") or "0"


async def get_json(http: httpx.AsyncClient, url: str, params: dict[str, str]) -> dict:
    response = await http.get(url, params=params)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise UpstreamError("the data service returned an unexpected response")
    return body


async def query(http: httpx.AsyncClient, layer_url: str, where: str, out_fields: str,
                box: Box, simplify_degrees: float = 0) -> list[dict]:
    """Every feature intersecting the box, following the service's paging.

    simplify_degrees lets the server thin out vertices closer together than that.
    """
    min_lat, max_lat, min_lon, max_lon = box
    features: list[dict] = []
    offset = 0
    while True:
        params = {
            "where": where,
            "geometry": f"{_num(min_lon)},{_num(min_lat)},{_num(max_lon)},{_num(max_lat)}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": out_fields,
            "outSR": "4326",
            "geometryPrecision": "4",
            "orderByFields": "OBJECTID",
            "resultOffset": str(offset),
            "f": "geojson",
        }
        if simplify_degrees > 0:
            params["maxAllowableOffset"] = _num(simplify_degrees)
        body = await get_json(http, layer_url + "/query", params)

        page = body.get("features")
        if not isinstance(page, list):
            # ArcGIS reports failures (including its per-minute request quota) as a 200 with an error body.
            error = body.get("error")
            busy = isinstance(error, dict) and error.get("code") == 429
            raise UpstreamError("the data service is rate-limiting requests; it will be retried shortly" if busy
                                else "the data service returned an unexpected response")
        features.extend(page)

        properties = body.get("properties")
        more = body.get("exceededTransferLimit") is True or (
            isinstance(properties, dict) and properties.get("exceededTransferLimit") is True)
        if not more or not page:
            return features
        offset += len(page)


def _geometry(feature: dict) -> tuple[str, list]:
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return "", []
    return geometry.get("type") or "", geometry.get("coordinates") or []


def _points(points: list) -> list[list[float]]:
    return [[float(p[0]), float(p[1])] for p in points]


def lines(feature: dict) -> list[list[list[float]]]:
    """The lines of a LineString or MultiLineString feature, as [lon, lat] points."""
    kind, coords = _geometry(feature)
    parts = coords if kind == "MultiLineString" else [coords] if kind == "LineString" else []
    return [_points(line) for line in parts]


def polygons(feature: dict) -> list[list[list[list[float]]]]:
    """The polygons of a Polygon or MultiPolygon feature, each as rings of [lon, lat] points."""
    kind, coords = _geometry(feature)
    parts = coords if kind == "MultiPolygon" else [coords] if kind == "Polygon" else []
    return [[_points(ring) for ring in polygon] for polygon in parts]


def text(properties: dict, name: str) -> str:
    value = properties.get(name)
    return value.strip() if isinstance(value, str) else ""
