"""
Reusable SMS Service Interface for Mana Rythu Mitra.

IMPORTANT STATUS:
No live SMS provider is integrated or configured yet. This module provides a
provider-agnostic, environment-driven interface ready to support:
- Farmer OTPs (registration & login)
- Buyer OTPs (registration)
- Renter OTPs (future Phase 2 registration & login)
- Transactional notifications (e.g., booking requests, approvals, cancellations)

Environment variables (all optional until a live provider is selected):
- SMS_PROVIDER: Provider identifier (default: "http_generic" when URL + API key are set)
- SMS_PROVIDER_API_KEY: Provider authentication key
- SMS_GATEWAY_URL: Provider HTTP endpoint URL
- SMS_SENDER_ID: Authorized sender header ID (optional, default: "RYTHUM")

Security guarantees:
- When `settings.DEBUG` is False (production), OTPs are NEVER returned in responses,
  NEVER printed to stdout, NEVER logged, and dev-mode bypass is strictly disabled.
- Exception details, API keys, and gateway URLs are NEVER exposed to callers or logs.
"""

from __future__ import annotations

import logging
import os
import urllib.parse
import urllib.request
from typing import Any, Dict

from django.conf import settings

from ..translations import translate

logger = logging.getLogger(__name__)


_PURPOSE_LABELS = {
    "farmer_login": "Farmer Login",
    "farmer_register": "Farmer Registration",
    "buyer_register": "Buyer Registration",
    "renter_login": "Renter Login",
    "renter_register": "Renter Registration",
    "verification": "Verification",
}


def get_sms_backend_name() -> str:
    """Return the configured SMS backend name, or 'unconfigured' if none is set."""
    if not is_sms_configured():
        return "unconfigured"
    return os.environ.get("SMS_PROVIDER", "").strip() or "http_generic"


def is_sms_configured() -> bool:
    """Return True only when both SMS gateway URL and API key are configured."""
    api_key = os.environ.get("SMS_PROVIDER_API_KEY", "").strip()
    gateway_url = os.environ.get("SMS_GATEWAY_URL", "").strip()
    return bool(api_key and gateway_url)


def send_sms(mobile: str, message: str, language: str = "English") -> Dict[str, Any]:
    """
    Send a generic SMS message via the configured HTTP provider.
    Safe for transactional notifications (never logs message body or secrets).

    Returns a dict with:
        sent (bool), error_code (str|None), message (str)
    """
    if not is_sms_configured():
        return {
            "sent": False,
            "error_code": "sms_not_configured",
            "message": translate(language, "otp_err_sms_unavailable"),
        }

    api_key = os.environ.get("SMS_PROVIDER_API_KEY", "").strip()
    gateway_url = os.environ.get("SMS_GATEWAY_URL", "").strip()
    sender_id = os.environ.get("SMS_SENDER_ID", "RYTHUM").strip() or "RYTHUM"

    # Reject non-HTTPS endpoints in production
    if not settings.DEBUG and not gateway_url.lower().startswith("https://"):
        logger.error("SMS gateway configuration error: HTTPS is required in production.")
        return {
            "sent": False,
            "error_code": "sms_delivery_failed",
            "message": translate(language, "otp_err_sms_failed"),
        }

    try:
        payload = urllib.parse.urlencode({
            "apikey": api_key,
            "sender": sender_id,
            "numbers": mobile,
            "message": message,
        }).encode("utf-8")

        req = urllib.request.Request(gateway_url, data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status in (200, 201, 202):
                return {
                    "sent": True,
                    "error_code": None,
                    "message": translate(language, "otp_sent_sms"),
                }

        logger.error("SMS gateway returned non-success status code: %s", response.status)
        return {
            "sent": False,
            "error_code": "sms_delivery_failed",
            "message": translate(language, "otp_err_sms_failed"),
        }
    except Exception as exc:
        # Log only the exception type — never OTP, message body, URL, or raw trace details
        logger.error("SMS gateway dispatch failed (%s).", type(exc).__name__)
        return {
            "sent": False,
            "error_code": "sms_delivery_failed",
            "message": translate(language, "otp_err_sms_failed"),
        }


def send_otp_sms(
    mobile: str,
    otp: str,
    purpose: str = "verification",
    language: str = "English",
    expiry_minutes: int = 5,
) -> Dict[str, Any]:
    """
    Dispatch a 6-digit OTP SMS for Farmer, Buyer, or Renter authentication.

    Behavior:
    1. If SMS provider is NOT configured:
       - When DEBUG=True: enables clearly labeled local Development Mode
         (prints test OTP to local console and returns dev_otp).
       - When DEBUG=False: FAILS CLOSED. Never prints, logs, or returns OTP.
    2. If SMS provider IS configured:
       - Sends via `send_sms(...)`.
       - Never returns dev_otp, even on failure.
       - Never logs or leaks the OTP or exception text.

    Returns:
        dict with keys: sent, is_development_mode, dev_otp, error_code, message
    """
    if not is_sms_configured():
        if settings.DEBUG:
            label = _PURPOSE_LABELS.get(purpose, "Verification")
            print("\n==================================================")
            print(f"[Mana Rythu Mitra DEV MODE] SMS provider not configured.")
            print(f"Purpose: {label} | Mobile: ******{mobile[-4:]}")
            print(f"Development Test OTP: {otp}")
            print("==================================================\n")
            return {
                "sent": False,
                "is_development_mode": True,
                "dev_otp": otp,
                "error_code": None,
                "message": translate(language, "otp_dev_mode_notice"),
            }

        # Production (DEBUG=False): strict fail-closed — no OTP output or bypass
        logger.error("OTP SMS requested while SMS provider is unconfigured (DEBUG=False).")
        return {
            "sent": False,
            "is_development_mode": False,
            "dev_otp": None,
            "error_code": "sms_not_configured",
            "message": translate(language, "otp_err_sms_unavailable"),
        }

    label = _PURPOSE_LABELS.get(purpose, "Verification")
    message_body = (
        f"Your Mana Rythu Mitra {label} OTP is {otp}. "
        f"Valid for {expiry_minutes} minutes. Do not share."
    )
    result = send_sms(mobile=mobile, message=message_body, language=language)
    return {
        "sent": bool(result.get("sent")),
        "is_development_mode": False,
        "dev_otp": None,
        "error_code": result.get("error_code"),
        "message": result.get("message", translate(language, "otp_err_sms_failed")),
    }


def send_buyer_otp_sms(mobile: str, otp: str, language: str = "English") -> Dict[str, Any]:
    """Backward-compatible wrapper for Buyer registration OTP dispatch."""
    return send_otp_sms(mobile=mobile, otp=otp, purpose="buyer_register", language=language)
