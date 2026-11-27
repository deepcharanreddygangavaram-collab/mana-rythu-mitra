"""
SMS Notification Service for Rythu Mitra.

Handles OTP delivery for Buyer and Farmer registrations.
Reads SMS gateway endpoints and API credentials strictly from environment variables:
- SMS_PROVIDER_API_KEY: Provider authentication key.
- SMS_GATEWAY_URL: Provider HTTP endpoint URL.
- SMS_SENDER_ID: Authorized sender header ID (optional).

If credentials are not configured in the environment, safely provides a development-only
test OTP mode clearly labeled as such, avoiding simulated claims of delivery or hardcoded secrets.
"""

import os
import time
from typing import Any, Dict, Optional


def is_sms_configured() -> bool:
    """
    Checks whether an SMS provider endpoint and API key are configured in environment variables.
    """
    api_key = os.environ.get("SMS_PROVIDER_API_KEY")
    gateway_url = os.environ.get("SMS_GATEWAY_URL")
    return bool(api_key and gateway_url)


def send_buyer_otp_sms(mobile: str, otp: str) -> Dict[str, Any]:
    """
    Dispatches a 6-digit registration verification OTP to the specified buyer mobile number.

    Behavior:
    1. If environment variables are missing, activates Development Mode with test OTP.
    2. If environment variables are present, dispatches via configured HTTP gateway safely.
    3. Never exposes secrets or OTP in production logs.

    Returns:
        dict:
            - sent (bool): True if dispatched via real SMS, False otherwise.
            - is_development_mode (bool): True if operating in development mode without gateway.
            - message (str): User-facing status message in Telugu & English.
            - dev_otp (str or None): OTP string only provided when is_development_mode is True.
    """
    if not is_sms_configured():
        # Development Mode: SMS credentials not set
        print(f"\n==================================================")
        print(f"🛠️ [Rythu Mitra DEV MODE] SMS Gateway unconfigured.")
        print(f"📱 Buyer Mobile: {mobile}")
        print(f"🔑 Development Test OTP: {otp}")
        print(f"==================================================\n")

        return {
            "sent": False,
            "is_development_mode": True,
            "dev_otp": otp,
            "message": "డెవలప్‌మెంట్ మోడ్: SMS గేట్‌వే కాన్ఫిగర్ చేయబడలేదు. టెస్ట్ OTP క్రింద చూపబడింది / Development Mode: SMS gateway not configured. Test OTP provided below.",
        }

    # Production / Configured SMS Gateway Execution
    api_key = os.environ.get("SMS_PROVIDER_API_KEY")
    gateway_url = os.environ.get("SMS_GATEWAY_URL")
    sender_id = os.environ.get("SMS_SENDER_ID", "RYTHUM")

    try:
        import urllib.request
        import urllib.parse
        import json

        message_body = f"Your Rythu Mitra Buyer verification code is {otp}. Valid for 5 minutes. Do not share."

        data = urllib.parse.urlencode({
            "apikey": api_key,
            "sender": sender_id,
            "numbers": mobile,
            "message": message_body,
        }).encode("utf-8")

        req = urllib.request.Request(gateway_url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status in (200, 201, 202):
                return {
                    "sent": True,
                    "is_development_mode": False,
                    "dev_otp": None,
                    "message": "మీ మొబైల్ నంబర్‌కు OTP పంపబడింది / OTP has been sent to your mobile number via SMS.",
                }
            else:
                return {
                    "sent": False,
                    "is_development_mode": False,
                    "dev_otp": None,
                    "message": "SMS సర్వర్‌తో కమ్యూనికేట్ చేయడంలో లోపం సంభవించింది / Failed to dispatch SMS through provider.",
                }
    except Exception as exc:
        return {
            "sent": False,
            "is_development_mode": False,
            "dev_otp": None,
            "message": f"SMS గేట్‌వే లోపం / SMS Gateway error: {str(exc)}",
        }
