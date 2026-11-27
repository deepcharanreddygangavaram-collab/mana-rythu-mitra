"""
Geocoding and Location Utilities for Rythu Mitra.
Uses OpenStreetMap Nominatim with standard urllib (no external dependencies)
and Haversine distance calculation for nearby farmer-buyer discovery.
"""

import json
import math
import urllib.request
import urllib.parse
from decimal import Decimal, InvalidOperation

USER_AGENT = "RythuMitra-AgriPlatform/1.0 (Location Services for Farmers and Buyers)"


def validate_coordinates(lat, lon):
    """
    Validates latitude and longitude values.
    Returns (is_valid, float_lat, float_lon).
    """
    if lat is None or lon is None:
        return False, None, None
    try:
        f_lat = float(lat)
        f_lon = float(lon)
        if -90.0 <= f_lat <= 90.0 and -180.0 <= f_lon <= 180.0:
            return True, f_lat, f_lon
    except (ValueError, TypeError, InvalidOperation):
        pass
    return False, None, None


def reverse_geocode(lat, lon):
    """
    Performs reverse geocoding for a latitude/longitude pair.
    Returns a structured dictionary with state, district, village/town, pincode, and address.
    """
    is_valid, f_lat, f_lon = validate_coordinates(lat, lon)
    if not is_valid:
        return {"success": False, "error": "Invalid coordinates provided."}

    url = (
        f"https://nominatim.openstreetmap.org/reverse"
        f"?format=json&lat={f_lat}&lon={f_lon}&addressdetails=1&zoom=18"
    )

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "en,te",
        }
    )

    try:
        with urllib.request.urlopen(req, timeout=4.5) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                addr = data.get("address", {})

                # Extract state
                state = addr.get("state") or addr.get("region") or ""

                # Extract district
                district = (
                    addr.get("state_district")
                    or addr.get("county")
                    or addr.get("district")
                    or addr.get("city")
                    or ""
                )

                # Extract village/town
                village = (
                    addr.get("village")
                    or addr.get("town")
                    or addr.get("suburb")
                    or addr.get("neighbourhood")
                    or addr.get("hamlet")
                    or addr.get("city_district")
                    or addr.get("city")
                    or ""
                )

                # Extract PIN code
                pincode = addr.get("postcode", "").strip()

                # Build readable street/area address
                address_parts = []
                for key in ["road", "neighbourhood", "suburb", "amenity", "commercial", "industrial"]:
                    val = addr.get(key)
                    if val and val not in address_parts:
                        address_parts.append(val)

                detailed_address = ", ".join(address_parts) if address_parts else data.get("display_name", "")

                return {
                    "success": True,
                    "latitude": f_lat,
                    "longitude": f_lon,
                    "state": state,
                    "district": district,
                    "village": village,
                    "pincode": pincode,
                    "address": detailed_address,
                    "display_name": data.get("display_name", ""),
                }
    except Exception as e:
        # Graceful fallback on network timeout or service issues
        return {
            "success": False,
            "error": f"Reverse geocoding unavailable: {str(e)}",
            "latitude": f_lat,
            "longitude": f_lon,
        }

    return {"success": False, "error": "Unable to fetch location details."}


def search_places(query):
    """
    Searches places, mandis, villages, or landmarks in India based on query string.
    Returns a list of location suggestion dicts.
    """
    q = (query or "").strip()
    if not q or len(q) < 2:
        return {"success": True, "results": []}

    encoded_query = urllib.parse.quote(q)
    url = (
        f"https://nominatim.openstreetmap.org/search"
        f"?q={encoded_query}&format=json&countrycodes=in&addressdetails=1&limit=6"
    )

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "en,te",
        }
    )

    try:
        with urllib.request.urlopen(req, timeout=4.5) as response:
            if response.status == 200:
                raw_results = json.loads(response.read().decode("utf-8"))
                parsed = []
                for item in raw_results:
                    addr = item.get("address", {})
                    lat = float(item.get("lat"))
                    lon = float(item.get("lon"))

                    state = addr.get("state") or addr.get("region") or ""
                    district = (
                        addr.get("state_district")
                        or addr.get("county")
                        or addr.get("district")
                        or addr.get("city")
                        or ""
                    )
                    village = (
                        addr.get("village")
                        or addr.get("town")
                        or addr.get("suburb")
                        or addr.get("city")
                        or addr.get("hamlet")
                        or item.get("name")
                        or ""
                    )
                    pincode = addr.get("postcode", "").strip()

                    parsed.append({
                        "display_name": item.get("display_name", ""),
                        "name": item.get("name", ""),
                        "latitude": lat,
                        "longitude": lon,
                        "state": state,
                        "district": district,
                        "village": village,
                        "pincode": pincode,
                    })

                return {"success": True, "results": parsed}
    except Exception as e:
        return {"success": False, "error": str(e), "results": []}

    return {"success": True, "results": []}


def haversine_distance(lat1, lon1, lat2, lon2):
    """
    Computes geographical distance in kilometers between two points (lat1, lon1) and (lat2, lon2).
    Returns distance in km rounded to 1 decimal place, or None if inputs are invalid.
    """
    v1, f_lat1, f_lon1 = validate_coordinates(lat1, lon1)
    v2, f_lat2, f_lon2 = validate_coordinates(lat2, lon2)
    if not (v1 and v2):
        return None

    # Earth radius in kilometers
    r = 6371.0

    phi1 = math.radians(f_lat1)
    phi2 = math.radians(f_lat2)
    delta_phi = math.radians(f_lat2 - f_lat1)
    delta_lambda = math.radians(f_lon2 - f_lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    distance = r * c
    return round(distance, 1)
