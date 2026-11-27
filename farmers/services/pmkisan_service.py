"""
PM-KISAN Data Service for Rythu Mitra.

Fetches data from data.gov.in PM-KISAN API resources using Python standard library.
Reads API credentials from environment variables to ensure zero hardcoded secrets.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional


class PMKisanAPIError(Exception):
    """Custom exception raised for PM-KISAN API errors."""
    pass


def fetch_pmkisan_data(
    api_key: Optional[str] = None,
    endpoint_url: Optional[str] = None,
    limit: int = 2,
    offset: int = 0,
    state: Optional[str] = None,
    district: Optional[str] = None,
    installment_no: Optional[int] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    """
    Fetch a small JSON response from a configured data.gov.in PM-KISAN endpoint.

    Parameters:
        api_key (str, optional): data.gov.in API key. If not provided,
            reads from DATA_GOV_IN_API_KEY environment variable.
        endpoint_url (str, optional): Target resource URL on data.gov.in.
            If not provided, reads from DATA_GOV_IN_RESOURCE_URL environment variable.
        limit (int): Number of records to request (defaults to 2).
        offset (int): Offset for pagination (defaults to 0).
        state (str, optional): State filter (e.g. 'ANDHRA PRADESH').
        district (str, optional): District filter (e.g. 'GUNTUR').
        installment_no (int, optional): Installment release number.
        timeout (int): Network timeout in seconds (defaults to 20).

    Returns:
        dict: Parsed JSON response payload from the government API.

    Raises:
        PMKisanAPIError: On configuration errors, HTTP failures, or invalid JSON.
    """
    # 1. Resolve API Key
    resolved_api_key = api_key or os.environ.get("DATA_GOV_IN_API_KEY")
    if not resolved_api_key:
        raise PMKisanAPIError(
            "API key is missing. Set the 'DATA_GOV_IN_API_KEY' environment variable "
            "or provide it via the --api-key argument. Never commit secret keys."
        )

    # 2. Resolve Endpoint URL
    resolved_endpoint = endpoint_url or os.environ.get("DATA_GOV_IN_RESOURCE_URL")
    if not resolved_endpoint:
        raise PMKisanAPIError(
            "API endpoint URL is missing. Set the 'DATA_GOV_IN_RESOURCE_URL' environment variable "
            "or pass it via the --endpoint argument. (e.g. https://api.data.gov.in/resource/<resource-id>)"
        )

    # 3. Construct Query Parameters
    params: Dict[str, str] = {
        "api-key": resolved_api_key,
        "format": "json",
        "offset": str(max(0, offset)),
        "limit": str(max(1, limit)),
    }

    if state:
        params["filters[StateName]"] = state.strip()
    if district:
        params["filters[DistrictName]"] = district.strip()
    if installment_no is not None:
        params["filters[InstallmentReleaseNo]"] = str(installment_no).strip()

    query_string = urllib.parse.urlencode(params)
    separator = "&" if "?" in resolved_endpoint else "?"
    full_url = f"{resolved_endpoint}{separator}{query_string}"

    # 4. Prepare and Execute HTTP Request
    headers = {
        "User-Agent": "RythuMitra-AgriculturePlatform/1.0 (Agriculture Advisory; Python/Django)",
        "Accept": "application/json",
    }
    request = urllib.request.Request(full_url, headers=headers)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status_code = response.getcode()
            response_bytes = response.read()

            try:
                data = json.loads(response_bytes.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as decode_err:
                raise PMKisanAPIError(
                    f"Invalid JSON received from API (HTTP {status_code}): {decode_err}"
                )

            return data

    except urllib.error.HTTPError as http_err:
        # Sanitize message to prevent leaking credentials
        error_msg = f"HTTP {http_err.code} Error: {http_err.reason}"
        try:
            error_body = http_err.read().decode("utf-8", errors="replace")
            # Parse error json if provided by data.gov.in
            error_json = json.loads(error_body)
            if "message" in error_json:
                error_msg += f" - {error_json['message']}"
        except Exception:
            pass
        raise PMKisanAPIError(error_msg) from None

    except urllib.error.URLError as url_err:
        raise PMKisanAPIError(f"Network connection failed: {url_err.reason}") from None

    except TimeoutError:
        raise PMKisanAPIError(f"Request timed out after {timeout} seconds.") from None
