
"""
Geocoding and Location Utilities for Mana Rythu Mitra.

Uses:
- Google Geocoding API v4 for reverse geocoding.
- Google Places API (New) for searching known places.
- Haversine calculation for nearby farmer-buyer discovery.
"""

import json
import math
import logging
import os
import urllib.request
import urllib.parse
import urllib.error

from decimal import InvalidOperation

logger = logging.getLogger(__name__)

GOOGLE_GEOCODING_URL = "https://geocode.googleapis.com/v4/geocode/location"
GOOGLE_PLACES_URL = "https://places.googleapis.com/v1/places:searchText"


def validate_coordinates(lat, lon):
    """
    Validates latitude and longitude.
    Returns (is_valid, float_lat, float_lon).
    """
    if lat is None or lon is None:
        return False, None, None

    try:
        f_lat = float(lat)
        f_lon = float(lon)

        if (
            math.isfinite(f_lat)
            and math.isfinite(f_lon)
            and -90.0 <= f_lat <= 90.0
            and -180.0 <= f_lon <= 180.0
        ):
            return True, f_lat, f_lon

    except (ValueError, TypeError, InvalidOperation):
        pass

    return False, None, None


def _get_api_key():
    """Reads the Google Maps API key from the server environment."""
    return os.getenv("GOOGLE_MAPS_API_KEY", "").strip()


def _get_component(components, component_types):
    """Finds an address component by its Google address types."""

    for component in components:
        types = component.get("types", [])

        for component_type in component_types:
            if component_type in types:
                return (
                    component.get("longText")
                    or component.get("shortText")
                    or ""
                )

    return ""


def _parse_google_address(result, lat=None, lon=None):
    """
    Converts Google's address response into the structure
    already used by the Mana Rythu Mitra registration form.
    """

    components = result.get("addressComponents", [])

    state = _get_component(
        components,
        ["administrative_area_level_1"]
    )

    district = _get_component(
    components,
    [
        "administrative_area_level_3",
        "administrative_area_level_2",
    ]
)
    village = _get_component(
        components,
        [
            "locality",
            "postal_town",
            "sublocality_level_1",
            "administrative_area_level_3",
            "administrative_area_level_4",
            "neighborhood",
        ]
    )

    pincode = _get_component(
        components,
        ["postal_code"]
    )

    # Use a readable address if Google provides one.
    address = result.get("formattedAddress", "")

    display_name = address or result.get("displayName", {}).get("text", "")

    location = result.get("location", {})

    latitude = lat
    longitude = lon

    if latitude is None:
        latitude = location.get("latitude")

    if longitude is None:
        longitude = location.get("longitude")

    return {
        "success": True,
        "latitude": latitude,
        "longitude": longitude,
        "state": state,
        "district": district,
        "village": village,
        "pincode": pincode,
        "address": address,
        "display_name": display_name,
    }


def reverse_geocode(lat, lon):
    """
    Converts GPS coordinates or manually selected map-pin
    coordinates into a readable address using Google Geocoding API v4.
    """

    is_valid, f_lat, f_lon = validate_coordinates(lat, lon)

    if not is_valid:
        return {
            "success": False,
            "error": "Invalid coordinates provided."
        }

    api_key = _get_api_key()

    if not api_key:
        logger.error("GOOGLE_MAPS_API_KEY is not configured.")
        return {
            "success": False,
            "error": "Location service is not configured."
        }

    try:
        url = (
            f"{GOOGLE_GEOCODING_URL}/"
            f"{f_lat},{f_lon}?"
            f"{urllib.parse.urlencode({'key': api_key, 'languageCode': 'en'})}"
        )

        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json"},
            method="GET"
        )

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))

        results = data.get("results", [])

        if not results:
            return {
                "success": False,
                "error": "No address found for these coordinates.",
                "latitude": f_lat,
                "longitude": f_lon,
            }

        # Prefer an Indian address if Google returns one.
        result = results[0]

        for candidate in results:
            country = _get_component(
                candidate.get("addressComponents", []),
                ["country"]
            )

            if country.lower() in ("india", "भारत"):
                result = candidate
                break

        return _parse_google_address(result, f_lat, f_lon)

    except urllib.error.HTTPError as e:
        logger.error("Google reverse geocoding HTTP error: %s", e.code)

    except Exception:
        logger.exception("Google reverse geocoding failed.")

    return {
        "success": False,
        "error": "Unable to fetch location details. Please try again.",
        "latitude": f_lat,
        "longitude": f_lon,
    }


def search_places(query):
    """
    Searches Google Places for villages, towns, markets,
    mandis and landmarks in India.

    Returns the same results structure expected by the frontend.
    """

    q = (query or "").strip()

    if not q or len(q) < 2:
        return {"success": True, "results": []}

    api_key = _get_api_key()

    if not api_key:
        logger.error("GOOGLE_MAPS_API_KEY is not configured.")
        return {
            "success": False,
            "error": "Location service is not configured.",
            "results": [],
        }

    try:
        payload = {
            "textQuery": q + ", India",
            "languageCode": "en",
            "regionCode": "IN",
            "pageSize": 6,
        }

        body = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(
            GOOGLE_PLACES_URL,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Goog-Api-Key": api_key,
                "X-Goog-FieldMask": (
                    "places.id,"
                    "places.displayName,"
                    "places.formattedAddress,"
                    "places.location,"
                    "places.addressComponents"
                ),
            },
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))

        parsed = []

        for item in data.get("places", []):
            location = item.get("location", {})

            lat = location.get("latitude")
            lon = location.get("longitude")

            valid, f_lat, f_lon = validate_coordinates(lat, lon)

            if not valid:
                continue

            address_data = _parse_google_address(
                item,
                f_lat,
                f_lon
            )

            name = item.get("displayName", {}).get("text", "")

            parsed.append({
                "display_name": item.get(
                    "formattedAddress",
                    name
                ),
                "name": name,
                "latitude": f_lat,
                "longitude": f_lon,
                "state": address_data["state"],
                "district": address_data["district"],
                "village": address_data["village"] or name,
                "pincode": address_data["pincode"],
                "place_id": item.get("id", ""),
            })

        return {
            "success": True,
            "results": parsed
        }

    except urllib.error.HTTPError as e:
        logger.error("Google Places HTTP error: %s", e.code)

    except Exception:
        logger.exception("Google Places search failed.")

    return {
        "success": False,
        "error": "Place search is temporarily unavailable.",
        "results": [],
    }


def haversine_distance(lat1, lon1, lat2, lon2):
    """
    Calculates geographical distance in kilometers
    between two coordinates.
    """

    v1, f_lat1, f_lon1 = validate_coordinates(lat1, lon1)
    v2, f_lat2, f_lon2 = validate_coordinates(lat2, lon2)

    if not (v1 and v2):
        return None

    r = 6371.0

    phi1 = math.radians(f_lat1)
    phi2 = math.radians(f_lat2)

    delta_phi = math.radians(f_lat2 - f_lat1)
    delta_lambda = math.radians(f_lon2 - f_lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1)
        * math.cos(phi2)
        * (math.sin(delta_lambda / 2.0) ** 2)
    )

    c = 2.0 * math.atan2(
        math.sqrt(a),
        math.sqrt(1.0 - a)
    )

    return round(r * c, 1)
