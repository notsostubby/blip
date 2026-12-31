"""Looks up a US airport by FAA identifier (RDU, 5W5) or ICAO code (KRDU, PANC) in the FAA's open "US_Airport" dataset."""

import re

import httpx

from . import arcgis
from .store import UpstreamError

QUERY_URL = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/US_Airport/FeatureServer/0/query"
CODE = re.compile(r"[A-Z0-9]{2,4}")


async def find(http: httpx.AsyncClient, code: str | None) -> dict | None:
    """The airport as {code, name, city, state, latitude, longitude}, or None if the code is invalid or unknown."""
    code = (code or "").strip().upper()
    if not CODE.fullmatch(code):
        return None                 # this check is also what keeps the query below safe to build

    # Accept either form: "RDU" also tries KRDU, "KRDU" also tries RDU.
    clauses = [f"IDENT='{code}'", f"ICAO_ID='{code}'"]
    if len(code) == 3:
        clauses.append(f"ICAO_ID='K{code}'")
    if len(code) == 4 and code[0] == "K":
        clauses.append(f"IDENT='{code[1:]}'")

    body = await arcgis.get_json(http, QUERY_URL, {
        "where": " OR ".join(clauses), "outFields": "IDENT,ICAO_ID,NAME,SERVCITY,STATE", "outSR": "4326", "f": "geojson"})
    features = body.get("features")
    if not isinstance(features, list):
        raise UpstreamError("the FAA airport service returned an unexpected response")

    matches = []
    for feature in features:
        geometry, p = feature.get("geometry"), feature.get("properties") or {}
        if not isinstance(geometry, dict):
            continue
        ident, icao = arcgis.text(p, "IDENT"), arcgis.text(p, "ICAO_ID")
        lon, lat = geometry["coordinates"][0], geometry["coordinates"][1]
        matches.append((ident == code or icao == code, {
            "code": icao or ident, "name": arcgis.text(p, "NAME"), "city": arcgis.text(p, "SERVCITY"),
            "state": arcgis.text(p, "STATE"), "latitude": round(float(lat), 5), "longitude": round(float(lon), 5)}))
    # An exact match on what was typed wins over the K-prefix guesses.
    matches.sort(key=lambda match: not match[0])
    return matches[0][1] if matches else None
