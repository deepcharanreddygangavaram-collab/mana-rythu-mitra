"""
Centralized, database-backed OTP Security Service for Mana Rythu Mitra.

Supports Farmer, Buyer, and Renter authentication flows with:
- Cryptographically secure OTP generation (`secrets.randbelow`)
- Salted HMAC-SHA256 hashing (plaintext OTPs are never stored in DB or session)
- Server-side expiry (default 5 minutes)
- Per-mobile resend cooldown (default 60 seconds)
- Per-mobile rate limiting across sessions (default 5 OTPs per 15 minutes)
- Per-OTP verification attempt limit (default 5 attempts)
- Automatic invalidation of previous OTPs when a new OTP is issued
- Single-use enforcement (verified OTPs are immediately marked used & invalidated)
- Fail-closed behavior in production when SMS is unconfigured or fails
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any, Dict

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from ..models import OTPRecord
from ..translations import translate
from . import sms_service

OTP_LENGTH = 6
VALID_OTP_PURPOSES = {choice[0] for choice in OTPRecord.PURPOSE_CHOICES}


def _get_setting_int(name: str, default: int) -> int:
    value = getattr(settings, name, default)
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def get_expiry_seconds() -> int:
    return _get_setting_int("OTP_EXPIRY_SECONDS", 300)


def get_resend_cooldown_seconds() -> int:
    return _get_setting_int("OTP_RESEND_COOLDOWN_SECONDS", 60)


def get_max_resends_per_window() -> int:
    return _get_setting_int("OTP_MAX_RESENDS_PER_WINDOW", 5)


def get_rate_window_seconds() -> int:
    return _get_setting_int("OTP_RATE_WINDOW_SECONDS", 900)


def get_max_attempts() -> int:
    return _get_setting_int("OTP_MAX_ATTEMPTS", 5)


def get_max_global_per_window() -> int:
    return _get_setting_int("OTP_MAX_GLOBAL_PER_WINDOW", 10)


def get_max_per_ip_per_window() -> int:
    return _get_setting_int("OTP_MAX_PER_IP_PER_WINDOW", 20)


def extract_client_ip(request) -> str | None:
    """
    Safely extract client IP for throttling. Uses REMOTE_ADDR directly
    to avoid trusting spoofable X-Forwarded-For values unless behind a known proxy.
    """
    ip = (request.META.get("REMOTE_ADDR") or "").strip()
    return ip[:45] if ip else None


def _check_and_bump_ip_limit(client_ip: str | None, window_seconds: int) -> bool:
    """Return True if request is allowed; False if IP rate limit is exceeded."""
    if not client_ip:
        return True
    max_per_ip = get_max_per_ip_per_window()
    cache_key = f"otp_ip_rl:{client_ip}"
    current = cache.get(cache_key)
    if current is None:
        cache.set(cache_key, 1, timeout=window_seconds)
        return True
    if int(current) >= max_per_ip:
        return False
    try:
        cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, int(current) + 1, timeout=window_seconds)
    return True


def generate_otp_code(length: int = OTP_LENGTH) -> str:
    """Generate a cryptographically secure numeric OTP."""
    upper = 10 ** length
    return f"{secrets.randbelow(upper):0{length}d}"


def hash_otp(otp: str, mobile: str, purpose: str, salt: str) -> str:
    """Compute a salted HMAC-SHA256 hash scoped to purpose and mobile number."""
    secret_bytes = str(settings.SECRET_KEY).encode("utf-8")
    message = f"{purpose}:{mobile}:{salt}:{otp}".encode("utf-8")
    return hmac.new(secret_bytes, message, hashlib.sha256).hexdigest()


def mask_mobile(mobile: str) -> str:
    """Return a privacy-safe masked mobile number."""
    if mobile and len(mobile) == 10:
        return f"+91 ******{mobile[-4:]}"
    if mobile and len(mobile) >= 4:
        return f"******{mobile[-4:]}"
    return "****"


def _is_valid_mobile(mobile: str) -> bool:
    return bool(mobile and len(mobile) == 10 and mobile.isdigit())


def issue_otp(
    mobile: str,
    purpose: str,
    language: str = "English",
    client_ip: str | None = None,
) -> Dict[str, Any]:
    """
    Generate, store (hashed), and dispatch a new OTP for `(mobile, purpose)`.

    Enforces:
    - Valid 10-digit mobile and valid purpose
    - Optional per-IP rolling rate limit (via Django cache)
    - Per-mobile resend cooldown
    - Per-mobile per-purpose rate limit over a rolling time window
    - Per-mobile cross-purpose global rate limit over a rolling time window
    - Invalidation of any previous active OTPs for `(mobile, purpose)`
    - Production fail-closed SMS check (no OTP leaked or usable if SMS fails)
    """
    mobile = (mobile or "").strip()
    if not _is_valid_mobile(mobile):
        return {
            "success": False,
            "error_code": "invalid_mobile",
            "message": translate(language, "login_err_mobile"),
        }

    if purpose not in VALID_OTP_PURPOSES:
        raise ValueError(f"Unsupported OTP purpose: {purpose}")

    expiry_seconds = get_expiry_seconds()
    cooldown_seconds = get_resend_cooldown_seconds()
    max_resends = get_max_resends_per_window()
    max_global = get_max_global_per_window()
    window_seconds = get_rate_window_seconds()
    max_attempts = get_max_attempts()

    if not _check_and_bump_ip_limit(client_ip, window_seconds):
        return {
            "success": False,
            "error_code": "rate_limited",
            "cooldown_active": True,
            "cooldown_remaining": cooldown_seconds,
            "message": translate(language, "otp_err_rate_limit"),
        }

    now = timezone.now()
    window_start = now - timedelta(seconds=window_seconds)

    with transaction.atomic():
        # Check cross-purpose rolling window limit for this mobile number
        global_recent_count = OTPRecord.objects.filter(
            mobile=mobile,
            created_at__gte=window_start,
        ).count()
        if global_recent_count >= max_global:
            return {
                "success": False,
                "error_code": "rate_limited",
                "cooldown_active": True,
                "cooldown_remaining": cooldown_seconds,
                "message": translate(language, "otp_err_rate_limit"),
            }

        # Check resend cooldown against latest record for (mobile, purpose)
        latest = (
            OTPRecord.objects
            .select_for_update()
            .filter(mobile=mobile, purpose=purpose)
            .order_by("-created_at")
            .first()
        )
        if latest and (now - latest.created_at).total_seconds() < cooldown_seconds:
            remaining = int(cooldown_seconds - (now - latest.created_at).total_seconds())
            remaining = max(1, remaining)
            return {
                "success": False,
                "error_code": "cooldown",
                "cooldown_active": True,
                "cooldown_remaining": remaining,
                "message": translate(language, "otp_err_cooldown").format(seconds=remaining),
            }

        # Check rolling window rate limit across all sessions
        recent_count = OTPRecord.objects.filter(
            mobile=mobile,
            purpose=purpose,
            created_at__gte=window_start,
        ).count()
        if recent_count >= max_resends:
            return {
                "success": False,
                "error_code": "rate_limited",
                "cooldown_active": True,
                "cooldown_remaining": cooldown_seconds,
                "message": translate(language, "otp_err_rate_limit"),
            }

        # Invalidate any previously active OTPs for this mobile & purpose
        OTPRecord.objects.filter(
            mobile=mobile,
            purpose=purpose,
            is_used=False,
            is_invalidated=False,
        ).update(is_invalidated=True)

        otp_code = generate_otp_code(OTP_LENGTH)
        salt = secrets.token_hex(16)
        otp_digest = hash_otp(otp_code, mobile, purpose, salt)
        expires_at = now + timedelta(seconds=expiry_seconds)

        # Create the record as failed/invalidated initially so it cannot be used
        # unless SMS delivery succeeds (or DEBUG dev mode is explicitly active).
        record = OTPRecord.objects.create(
            mobile=mobile,
            purpose=purpose,
            otp_hash=otp_digest,
            salt=salt,
            expires_at=expires_at,
            attempts=0,
            max_attempts=max_attempts,
            is_used=False,
            is_invalidated=True,
            delivery_status="failed",
        )

    # Dispatch outside the DB lock so network calls don't hold locks
    sms_result = sms_service.send_otp_sms(
        mobile=mobile,
        otp=otp_code,
        purpose=purpose,
        language=language,
        expiry_minutes=max(1, expiry_seconds // 60),
    )

    is_dev_mode = bool(settings.DEBUG and sms_result.get("is_development_mode"))
    was_sent = bool(sms_result.get("sent"))

    if not was_sent and not is_dev_mode:
        # Leave record invalidated and delivery_status="failed"
        return {
            "success": False,
            "error_code": sms_result.get("error_code") or "sms_delivery_failed",
            "message": sms_result.get("message") or translate(language, "otp_err_sms_failed"),
        }

    # Activate record only after confirmed dispatch or explicit DEBUG dev mode
    record.delivery_status = "sent" if was_sent else "dev"
    record.is_invalidated = False
    record.save(update_fields=["delivery_status", "is_invalidated"])

    return {
        "success": True,
        "error_code": None,
        "record_id": record.id,
        "is_development_mode": is_dev_mode,
        "dev_otp": otp_code if is_dev_mode else None,
        "cooldown": cooldown_seconds,
        "expires_in": expiry_seconds,
        "message": sms_result.get("message") or translate(language, "otp_sent_sms"),
    }


def verify_otp_code(
    mobile: str,
    purpose: str,
    entered_otp: str,
    language: str = "English",
) -> Dict[str, Any]:
    """
    Verify an OTP code against the latest active hashed `OTPRecord`.

    Enforces:
    - 6-digit numeric OTP format
    - Active (not used, not invalidated, sent or dev) record existence
    - Server-side expiry
    - Per-OTP verification attempt limit
    - Constant-time HMAC comparison
    - Single-use invalidation on success
    """
    mobile = (mobile or "").strip()
    entered_otp = (entered_otp or "").strip()

    if not _is_valid_mobile(mobile):
        return {
            "success": False,
            "error_code": "invalid_mobile",
            "message": translate(language, "login_err_mobile"),
        }

    if purpose not in VALID_OTP_PURPOSES:
        raise ValueError(f"Unsupported OTP purpose: {purpose}")

    if not (len(entered_otp) == OTP_LENGTH and entered_otp.isdigit()):
        return {
            "success": False,
            "error_code": "invalid_format",
            "message": translate(language, "otp_err_invalid"),
        }

    now = timezone.now()

    with transaction.atomic():
        record = (
            OTPRecord.objects
            .select_for_update()
            .filter(
                mobile=mobile,
                purpose=purpose,
                is_used=False,
                is_invalidated=False,
                delivery_status__in=("sent", "dev"),
            )
            .order_by("-created_at")
            .first()
        )

        if not record:
            return {
                "success": False,
                "error_code": "not_found",
                "expired": True,
                "message": translate(language, "otp_err_not_found"),
            }

        # Double-check production safety: never accept a dev-mode OTP when DEBUG=False
        if not settings.DEBUG and record.delivery_status == "dev":
            record.is_invalidated = True
            record.save(update_fields=["is_invalidated"])
            return {
                "success": False,
                "error_code": "not_found",
                "expired": True,
                "message": translate(language, "otp_err_not_found"),
            }

        if now >= record.expires_at:
            record.is_invalidated = True
            record.save(update_fields=["is_invalidated"])
            return {
                "success": False,
                "error_code": "expired",
                "expired": True,
                "message": translate(language, "otp_err_expired"),
            }

        if record.attempts >= record.max_attempts:
            record.is_invalidated = True
            record.save(update_fields=["is_invalidated"])
            return {
                "success": False,
                "error_code": "max_attempts",
                "max_attempts": True,
                "attempts_remaining": 0,
                "message": translate(language, "otp_err_max_attempts"),
            }

        expected_hash = record.otp_hash
        candidate_hash = hash_otp(entered_otp, mobile, purpose, record.salt)

        if hmac.compare_digest(candidate_hash, expected_hash):
            record.is_used = True
            record.is_invalidated = True
            record.save(update_fields=["is_used", "is_invalidated"])

            # Ensure no other active OTP remains usable for this mobile & purpose
            OTPRecord.objects.filter(
                mobile=mobile,
                purpose=purpose,
                is_used=False,
                is_invalidated=False,
            ).update(is_invalidated=True)

            return {
                "success": True,
                "error_code": None,
                "message": translate(language, "otp_verified_success"),
            }

        record.attempts += 1
        remaining = max(0, record.max_attempts - record.attempts)
        if remaining == 0:
            record.is_invalidated = True
            record.save(update_fields=["attempts", "is_invalidated"])
            return {
                "success": False,
                "error_code": "max_attempts",
                "max_attempts": True,
                "attempts_remaining": 0,
                "message": translate(language, "otp_err_max_attempts"),
            }

        record.save(update_fields=["attempts"])
        return {
            "success": False,
            "error_code": "invalid",
            "attempts_remaining": remaining,
            "message": translate(language, "otp_err_invalid_remaining").format(remaining=remaining),
        }
