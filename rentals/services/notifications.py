"""
Failure-safe SMS notification hooks for Mana Rythu Mitra rental bookings (Phase 4).

Reuses `farmers.services.sms_service.send_sms(...)`.
Guarantees:
- Never raises exceptions into booking views or rolls back booking transactions.
- Never includes OTPs, passwords, API keys, or sensitive internal details in messages or logs.
- Logs only exception type if dispatch fails.
"""

from __future__ import annotations

import logging

from farmers.services import sms_service

logger = logging.getLogger(__name__)


def _safe_send(mobile: str, message: str, language: str = "English", event: str = "booking") -> bool:
    try:
        result = sms_service.send_sms(mobile=mobile, message=message, language=language)
        return bool(result.get("sent"))
    except Exception as exc:
        logger.warning("Rental SMS notification failed for event=%s (%s).", event, type(exc).__name__)
        return False


def notify_booking_requested(booking) -> bool:
    """Notify the equipment owner that a new booking request arrived."""
    owner = booking.equipment.renter
    message = (
        f"Mana Rythu Mitra: New rental request #{booking.id} for {booking.equipment.name} "
        f"on {booking.date} ({booking.slot}) for {booking.acres} acres. "
        f"Estimated total: Rs.{booking.quoted_total}. Open your Owner Dashboard to review."
    )
    return _safe_send(owner.mobile, message, language=owner.preferred_language, event="booking_requested")


def notify_booking_accepted(booking) -> bool:
    """Notify the farmer that their rental booking request was accepted."""
    message = (
        f"Mana Rythu Mitra: Your booking #{booking.id} for {booking.equipment.name} "
        f"on {booking.date} ({booking.slot}) has been ACCEPTED. "
        f"Estimated total: Rs.{booking.quoted_total}. Pay the owner directly. Check My Bookings for contact details."
    )
    return _safe_send(booking.farmer.mobile, message, event="booking_accepted")


def notify_booking_declined(booking) -> bool:
    """Notify the farmer that their rental booking request was declined."""
    message = (
        f"Mana Rythu Mitra: Your booking #{booking.id} for {booking.equipment.name} "
        f"on {booking.date} ({booking.slot}) was declined. You can search other available equipment."
    )
    return _safe_send(booking.farmer.mobile, message, event="booking_declined")


def notify_booking_cancelled(booking) -> bool:
    """Notify the equipment owner that a farmer cancelled a booking."""
    owner = booking.equipment.renter
    message = (
        f"Mana Rythu Mitra: Booking #{booking.id} for {booking.equipment.name} "
        f"on {booking.date} ({booking.slot}) was cancelled by the farmer. The slot is now available again."
    )
    return _safe_send(owner.mobile, message, language=owner.preferred_language, event="booking_cancelled")
