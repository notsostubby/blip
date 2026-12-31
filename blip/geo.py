"""Distances and bearings on the globe. Ported from squawk's GeoService."""

from math import asin, atan2, cos, degrees, pi, radians, sin, sqrt

EARTH_RADIUS_KM = 6371.0
KM_PER_MILE = 1.609344


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle (haversine) distance between two points."""
    d_lat, d_lon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lon / 2) ** 2
    return 2.0 * EARTH_RADIUS_KM * asin(sqrt(a))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compass bearing from the first point to the second: 0 = north, 90 = east."""
    d_lon = radians(lon2 - lon1)
    y = sin(d_lon) * cos(radians(lat2))
    x = cos(radians(lat1)) * sin(radians(lat2)) - sin(radians(lat1)) * cos(radians(lat2)) * cos(d_lon)
    return (degrees(atan2(y, x)) + 360.0) % 360.0


def bounding_box(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lon, max_lon) of the square that contains the circle."""
    d_lat = radius_km / EARTH_RADIUS_KM * (180.0 / pi)
    d_lon = radius_km / (EARTH_RADIUS_KM * cos(radians(lat))) * (180.0 / pi)
    return lat - d_lat, lat + d_lat, lon - d_lon, lon + d_lon


def area_key(lat: float, lon: float, radius_km: float) -> str:
    """Names the stored files for one location and radius."""
    return f"{lat:.3f}_{lon:.3f}_{radius_km:.0f}"
