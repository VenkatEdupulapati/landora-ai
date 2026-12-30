"""AOI (Area of Interest) geometry, dynamic UTM projection, and Nominatim location search."""

from __future__ import annotations

import hashlib
import math
import time
from typing import Any

import requests
from pyproj import Transformer
from shapely import segmentize
from shapely.geometry import box, mapping, shape
from shapely.ops import transform
from shapely.validation import make_valid

from config import MAX_POLYGON_HOLES, MAX_POLYGON_VERTICES
from db import utc_now_iso

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = "LandoraAi-Urban-Growth-Simulator/1.0 (global-gis-platform)"

MAX_STUDY_AREA_KM2 = 625.0  # 25 km x 25 km safety cap for live raster performance
MIN_STUDY_AREA_KM2 = 0.05

_SEARCH_CACHE: dict[str, list[dict[str, Any]]] = {}
_REVERSE_CACHE: dict[str, dict[str, Any]] = {}
_LAST_NOMINATIM_CALL = 0.0


def compute_utm_epsg(lat: float, lon: float) -> tuple[int, str]:
    """Return the WGS84 UTM EPSG code and human-readable zone label for any (lat, lon)."""
    if not (-80.0 <= lat <= 84.0):
        raise ValueError("Latitude must be between -80 and 84 degrees for UTM projection.")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError("Longitude must be between -180 and 180 degrees.")

    zone = min(60, max(1, int(math.floor((lon + 180.0) / 6.0)) + 1))
    hemisphere = "N" if lat >= 0 else "S"
    epsg = (32600 + zone) if lat >= 0 else (32700 + zone)
    return epsg, f"WGS84 / UTM Zone {zone}{hemisphere}"


def _build_aoi_id(prefix: str, key_parts: tuple[Any, ...]) -> str:
    """Create a deterministic, filesystem-safe AOI identifier for caching."""
    raw = "|".join(str(p) for p in key_parts)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def _utm_polygon_to_geojson_feature_collection(
    utm_poly: Any,
    utm_epsg: int,
    properties: dict[str, Any],
) -> tuple[dict[str, Any], list[float]]:
    """Convert a UTM Shapely polygon into an EPSG:4326 GeoJSON FeatureCollection."""
    to_wgs84 = Transformer.from_crs(
        f"EPSG:{utm_epsg}", "EPSG:4326", always_xy=True
    ).transform
    # Densify slightly in UTM meters before transforming so the boundary tracks UTM edges cleanly.
    dense_utm = segmentize(utm_poly, max_segment_length=1000.0)
    wgs84_poly = transform(to_wgs84, dense_utm)
    minx, miny, maxx, maxy = wgs84_poly.bounds
    bbox_wgs84 = [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)]

    geojson = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
        "features": [
            {
                "type": "Feature",
                "properties": properties,
                "geometry": mapping(wgs84_poly),
            }
        ],
    }
    return geojson, bbox_wgs84


def create_square_aoi(
    name: str,
    center_lat: float,
    center_lon: float,
    width_km: float = 10.0,
    height_km: float = 10.0,
) -> dict[str, Any]:
    """Create an exact metric rectangle centered at (center_lat, center_lon) in local UTM."""
    area_km2 = round(width_km * height_km, 4)
    if area_km2 < MIN_STUDY_AREA_KM2 or area_km2 > MAX_STUDY_AREA_KM2:
        raise ValueError(
            f"Study area ({area_km2} km²) must be between {MIN_STUDY_AREA_KM2} and {MAX_STUDY_AREA_KM2} km²."
        )

    utm_epsg, zone_label = compute_utm_epsg(center_lat, center_lon)
    to_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{utm_epsg}", always_xy=True)
    cx, cy = to_utm.transform(center_lon, center_lat)

    half_w_m = (width_km * 1000.0) / 2.0
    half_h_m = (height_km * 1000.0) / 2.0
    utm_bounds = [
        round(cx - half_w_m, 3),
        round(cy - half_h_m, 3),
        round(cx + half_w_m, 3),
        round(cy + half_h_m, 3),
    ]
    utm_poly = box(*utm_bounds)
    exact_area_km2 = round(utm_poly.area / 1_000_000.0, 4)

    aoi_id = _build_aoi_id(
        "aoi",
        (
            round(center_lat, 5),
            round(center_lon, 5),
            round(width_km, 3),
            round(height_km, 3),
            utm_epsg,
        ),
    )

    props = {
        "aoi_id": aoi_id,
        "name": name,
        "center_lat": round(center_lat, 6),
        "center_lon": round(center_lon, 6),
        "width_km": round(width_km, 3),
        "height_km": round(height_km, 3),
        "area_km2": exact_area_km2,
        "utm_epsg": utm_epsg,
        "utm_zone_label": zone_label,
    }
    geojson, bbox_wgs84 = _utm_polygon_to_geojson_feature_collection(
        utm_poly, utm_epsg, props
    )

    return {
        **props,
        "bbox_wgs84": bbox_wgs84,
        "utm_bounds": utm_bounds,
        "geojson": geojson,
        "created_at": utc_now_iso(),
    }


def create_bbox_aoi(
    name: str,
    min_lon: float,
    min_lat: float,
    max_lon: float,
    max_lat: float,
) -> dict[str, Any]:
    """Create an AOI from a custom WGS84 bounding box selected on the map."""
    if min_lon >= max_lon or min_lat >= max_lat:
        raise ValueError("Invalid bounding box: minimum coordinates must be smaller than maximum coordinates.")

    center_lon = (min_lon + max_lon) / 2.0
    center_lat = (min_lat + max_lat) / 2.0
    utm_epsg, zone_label = compute_utm_epsg(center_lat, center_lon)

    to_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{utm_epsg}", always_xy=True).transform
    wgs_box = box(min_lon, min_lat, max_lon, max_lat)
    utm_poly = transform(to_utm, wgs_box)

    uminx, uminy, umaxx, umaxy = utm_poly.bounds
    width_km = round((umaxx - uminx) / 1000.0, 3)
    height_km = round((umaxy - uminy) / 1000.0, 3)
    area_km2 = round(utm_poly.area / 1_000_000.0, 4)

    if area_km2 < MIN_STUDY_AREA_KM2 or area_km2 > MAX_STUDY_AREA_KM2:
        raise ValueError(
            f"Selected custom area is {area_km2} km². Please choose an area between "
            f"{MIN_STUDY_AREA_KM2} km² and {MAX_STUDY_AREA_KM2} km² (max ~25 km × 25 km)."
        )

    utm_bounds = [round(uminx, 3), round(uminy, 3), round(umaxx, 3), round(umaxy, 3)]
    aoi_id = _build_aoi_id(
        "bbox",
        (round(min_lon, 5), round(min_lat, 5), round(max_lon, 5), round(max_lat, 5), utm_epsg),
    )

    props = {
        "aoi_id": aoi_id,
        "name": name,
        "center_lat": round(center_lat, 6),
        "center_lon": round(center_lon, 6),
        "width_km": width_km,
        "height_km": height_km,
        "area_km2": area_km2,
        "utm_epsg": utm_epsg,
        "utm_zone_label": zone_label,
    }
    geojson, bbox_wgs84 = _utm_polygon_to_geojson_feature_collection(
        utm_poly, utm_epsg, props
    )

    return {
        **props,
        "bbox_wgs84": bbox_wgs84,
        "utm_bounds": utm_bounds,
        "geojson": geojson,
        "created_at": utc_now_iso(),
    }


def _extract_polygon_from_geojson(payload: dict[str, Any]) -> Any:
    """Extract and validate a single WGS84 Polygon geometry from GeoJSON input."""
    if not isinstance(payload, dict):
        raise ValueError("Polygon GeoJSON must be a JSON object.")

    gtype = payload.get("type")
    if gtype == "FeatureCollection":
        features = payload.get("features") or []
        if not features:
            raise ValueError("Polygon FeatureCollection has no features.")
        geom_dict = features[0].get("geometry")
    elif gtype == "Feature":
        geom_dict = payload.get("geometry")
    else:
        geom_dict = payload

    if not geom_dict:
        raise ValueError("Missing GeoJSON geometry for polygon.")

    geom = shape(geom_dict)
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        raise ValueError("Drawn polygon geometry is empty.")
    if geom.geom_type == "MultiPolygon":
        # Keep the largest ring if make_valid split a tiny self-touching artifact.
        geom = max(geom.geoms, key=lambda g: g.area)
    if geom.geom_type != "Polygon":
        raise ValueError(f"Expected a Polygon geometry, received '{geom.geom_type}'.")
    vertex_count = len(geom.exterior.coords) + sum(len(r.coords) for r in geom.interiors)
    if vertex_count > MAX_POLYGON_VERTICES:
        raise ValueError(
            f"Polygon has {vertex_count} vertices (maximum allowed is {MAX_POLYGON_VERTICES}). Simplify boundary first."
        )
    if len(geom.interiors) > MAX_POLYGON_HOLES:
        raise ValueError(
            f"Polygon contains {len(geom.interiors)} holes (maximum allowed is {MAX_POLYGON_HOLES})."
        )
    return geom


def create_polygon_aoi(name: str, polygon_geojson: dict[str, Any]) -> dict[str, Any]:
    """Create a validated AOI from a user-drawn WGS84 polygon and project to local UTM."""
    wgs84_poly = _extract_polygon_from_geojson(polygon_geojson)
    min_lon, min_lat, max_lon, max_lat = wgs84_poly.bounds
    if not (-180.0 <= min_lon <= 180.0 and -180.0 <= max_lon <= 180.0):
        raise ValueError("Polygon longitudes must lie between -180 and 180 degrees.")
    if not (-80.0 <= min_lat <= 84.0 and -80.0 <= max_lat <= 84.0):
        raise ValueError("Polygon latitudes must lie between -80 and 84 degrees.")

    centroid = wgs84_poly.centroid
    center_lon = float(centroid.x)
    center_lat = float(centroid.y)
    utm_epsg, zone_label = compute_utm_epsg(center_lat, center_lon)

    to_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{utm_epsg}", always_xy=True).transform
    utm_poly = transform(to_utm, wgs84_poly)
    uminx, uminy, umaxx, umaxy = utm_poly.bounds
    width_km = round((umaxx - uminx) / 1000.0, 3)
    height_km = round((umaxy - uminy) / 1000.0, 3)
    area_km2 = round(utm_poly.area / 1_000_000.0, 4)

    if area_km2 < MIN_STUDY_AREA_KM2 or area_km2 > MAX_STUDY_AREA_KM2:
        raise ValueError(
            f"Drawn polygon area is {area_km2} km². Please draw an area between "
            f"{MIN_STUDY_AREA_KM2} km² and {MAX_STUDY_AREA_KM2} km²."
        )

    utm_bounds = [round(uminx, 3), round(uminy, 3), round(umaxx, 3), round(umaxy, 3)]
    bbox_wgs84 = [round(min_lon, 6), round(min_lat, 6), round(max_lon, 6), round(max_lat, 6)]
    ring_coords = [[round(float(x), 6), round(float(y), 6)] for x, y in wgs84_poly.exterior.coords]
    aoi_id = _build_aoi_id("poly", (tuple(tuple(c) for c in ring_coords), utm_epsg))

    props = {
        "aoi_id": aoi_id,
        "name": name.strip() or "Custom Polygon Area",
        "center_lat": round(center_lat, 6),
        "center_lon": round(center_lon, 6),
        "width_km": width_km,
        "height_km": height_km,
        "area_km2": area_km2,
        "utm_epsg": utm_epsg,
        "utm_zone_label": zone_label,
        "is_custom_polygon": True,
    }
    geojson = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:4326"}},
        "features": [
            {
                "type": "Feature",
                "properties": props,
                "geometry": mapping(wgs84_poly),
            }
        ],
    }

    return {
        **props,
        "bbox_wgs84": bbox_wgs84,
        "utm_bounds": utm_bounds,
        "geojson": geojson,
        "created_at": utc_now_iso(),
    }


def search_locations(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Search global places via OpenStreetMap Nominatim with caching and rate limiting."""
    global _LAST_NOMINATIM_CALL

    cleaned = query.strip()
    if len(cleaned) < 2:
        raise ValueError("Please enter at least 2 characters to search for a location.")

    cache_key = f"{cleaned.lower()}::{limit}"
    if cache_key in _SEARCH_CACHE:
        return _SEARCH_CACHE[cache_key]

    # Respect Nominatim 1 request/second policy.
    elapsed = time.monotonic() - _LAST_NOMINATIM_CALL
    if elapsed < 1.0:
        time.sleep(1.0 - elapsed)

    try:
        resp = requests.get(
            NOMINATIM_URL,
            params={
                "q": cleaned,
                "format": "jsonv2",
                "limit": limit,
                "addressdetails": 1,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=12,
        )
        _LAST_NOMINATIM_CALL = time.monotonic()
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Location search service (OpenStreetMap Nominatim) could not be reached: {exc}"
        ) from exc

    results: list[dict[str, Any]] = []
    for item in payload:
        raw_bbox = item.get("boundingbox")
        bbox_floats = None
        if isinstance(raw_bbox, list) and len(raw_bbox) == 4:
            # Nominatim returns [south, north, west, east]; normalize to [west, south, east, north].
            south, north, west, east = (float(x) for x in raw_bbox)
            bbox_floats = [west, south, east, north]

        display_name = item.get("display_name", cleaned)
        short_name = item.get("name") or display_name.split(",")[0].strip()
        results.append(
            {
                "display_name": display_name,
                "name": short_name,
                "lat": float(item["lat"]),
                "lon": float(item["lon"]),
                "place_type": item.get("type"),
                "boundingbox": bbox_floats,
            }
        )

    _SEARCH_CACHE[cache_key] = results
    return results


def reverse_geocode_location(lat: float, lon: float) -> dict[str, Any]:
    """Identify a human-readable global place name for any clicked globe coordinates."""
    global _LAST_NOMINATIM_CALL

    if not (-85.0 <= lat <= 85.0) or not (-180.0 <= lon <= 180.0):
        raise ValueError("Coordinates out of global geographic range.")

    utm_epsg, utm_label = compute_utm_epsg(max(-80.0, min(84.0, lat)), lon)
    cache_key = f"{round(lat, 3)}::{round(lon, 3)}"
    if cache_key in _REVERSE_CACHE:
        return {**_REVERSE_CACHE[cache_key], "utm_epsg": utm_epsg, "utm_zone_label": utm_label}

    elapsed = time.monotonic() - _LAST_NOMINATIM_CALL
    if elapsed < 1.0:
        time.sleep(1.0 - elapsed)

    fallback_name = f"Location ({lat:.4f}°, {lon:.4f}°)"
    try:
        resp = requests.get(
            NOMINATIM_REVERSE_URL,
            params={"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 10, "addressdetails": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        _LAST_NOMINATIM_CALL = time.monotonic()
        if resp.status_code == 200:
            data = resp.json()
            if data and not data.get("error"):
                addr = data.get("address") or {}
                short = (
                    addr.get("city")
                    or addr.get("town")
                    or addr.get("village")
                    or addr.get("county")
                    or addr.get("state_district")
                    or addr.get("state")
                    or addr.get("country")
                    or data.get("name")
                )
                country = addr.get("country")
                display = data.get("display_name") or fallback_name
                if short and country and country.lower() not in short.lower():
                    label = f"{short}, {country}"
                else:
                    label = short or display
                res = {
                    "name": label,
                    "display_name": display,
                    "country": country,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "is_ocean_or_unmapped": False,
                }
                _REVERSE_CACHE[cache_key] = res
                return {**res, "utm_epsg": utm_epsg, "utm_zone_label": utm_label}
    except requests.RequestException:
        pass

    res = {
        "name": fallback_name,
        "display_name": f"Selected Earth Coordinates ({lat:.4f}°, {lon:.4f}°)",
        "country": None,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "is_ocean_or_unmapped": True,
    }
    _REVERSE_CACHE[cache_key] = res
    return {**res, "utm_epsg": utm_epsg, "utm_zone_label": utm_label}
