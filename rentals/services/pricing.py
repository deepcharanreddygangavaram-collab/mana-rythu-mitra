"""
Server-side Decimal Pricing Service for Mana Rythu Mitra Farm Equipment Rentals.

TRAVEL CHARGE POLICY (Explicitly Confirmed):
Travel charges are **ROUND-TRIP**:
    round_trip_distance = one_way_distance × 2
    billable_distance = max(round_trip_distance - free_km, 0)
    travel_cost = billable_distance × rate_per_km

where `one_way_distance` is the Haversine distance (km) between the equipment
owner's saved location and the farmer's saved farm location. The free-kilometre
allowance (`free_travel_km`) applies to the combined round-trip distance.

All monetary calculations use Python `Decimal` with `ROUND_HALF_UP` quantization
to 2 decimal places. Floating-point arithmetic is never used for money.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict

TWO_PLACES = Decimal("0.01")
HECTARES_TO_ACRES = Decimal("2.471")
TWO = Decimal("2")
ZERO = Decimal("0.00")

TRAVEL_MODE = "round_trip"


def money(value: Decimal) -> Decimal:
    """Round a Decimal monetary value consistently to two decimal places."""
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def hectares_to_acres(hectares: Decimal) -> Decimal:
    """Convert hectares to acres using 1 hectare = 2.471 acres."""
    return (Decimal(hectares) * HECTARES_TO_ACRES).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def calculate_equipment_quote(equipment, acres: Decimal, one_way_distance_km: Decimal | float | int) -> Dict[str, Any]:
    """
    Calculate a transparent server-side rental quote for `equipment`.

    Parameters:
        equipment: `rentals.models.Equipment` instance
        acres: Positive `Decimal` acreage for the agricultural work
        one_way_distance_km: One-way Haversine distance between owner and farm (km)

    Returns:
        dict containing exact rounded Decimal values and metadata for display & snapshots.
    """
    acres_d = money(Decimal(str(acres)))
    if acres_d <= 0:
        raise ValueError("Acres must be greater than zero.")

    one_way_km = money(Decimal(str(one_way_distance_km)))
    if one_way_km < 0:
        raise ValueError("Distance cannot be negative.")

    rate = money(equipment.rental_rate)
    minimum_charge = money(equipment.minimum_charge)
    free_km = money(equipment.free_travel_km)
    rate_per_km = money(equipment.additional_rate_per_km)

    # Quantity calculation
    if equipment.price_unit == "per_hour":
        if equipment.hours_per_acre is None or equipment.hours_per_acre <= 0:
            raise ValueError("hours_per_acre must be positive for per-hour equipment.")
        hours_per_acre = money(equipment.hours_per_acre)
        estimated_hours = money(acres_d * hours_per_acre)
        quantity = estimated_hours
    else:
        hours_per_acre = None
        estimated_hours = None
        quantity = acres_d

    # Base cost
    base_cost = money(rate * quantity)

    # Round-trip travel cost: max((distance * 2) - free_km, 0) * rate_per_km
    round_trip_km = money(one_way_km * TWO)
    billable_travel_km = max(round_trip_km - free_km, ZERO)
    travel_cost = money(billable_travel_km * rate_per_km)

    # Operator cost
    if equipment.operator_included:
        operator_cost = ZERO
    else:
        operator_cost = money(equipment.operator_charge_per_job)

    # Fuel cost
    if equipment.fuel_included:
        fuel_cost = ZERO
    else:
        fuel_cost = money(equipment.fuel_charge_per_acre * acres_d)

    calculated_total = money(base_cost + travel_cost + operator_cost + fuel_cost)
    minimum_charge_applied = calculated_total < minimum_charge
    final_total = minimum_charge if minimum_charge_applied else calculated_total

    return {
        "travel_mode": TRAVEL_MODE,
        "acres": acres_d,
        "price_unit": equipment.price_unit,
        "rental_rate": rate,
        "hours_per_acre": hours_per_acre,
        "estimated_hours": estimated_hours,
        "quantity": quantity,
        "one_way_distance_km": one_way_km,
        "round_trip_distance_km": round_trip_km,
        "free_travel_km": free_km,
        "billable_travel_km": billable_travel_km,
        "rate_per_km": rate_per_km,
        "base_cost": base_cost,
        "travel_cost": travel_cost,
        "operator_included": bool(equipment.operator_included),
        "operator_cost": operator_cost,
        "fuel_included": bool(equipment.fuel_included),
        "fuel_cost": fuel_cost,
        "calculated_total": calculated_total,
        "minimum_charge": minimum_charge,
        "minimum_charge_applied": minimum_charge_applied,
        "final_total": final_total,
    }


def serialize_quote(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Convert Decimal values in a quote dict to 2-decimal strings for JSON storage."""
    out: Dict[str, Any] = {}
    for key, val in quote.items():
        if isinstance(val, Decimal):
            out[key] = f"{val:.2f}"
        else:
            out[key] = val
    return out
