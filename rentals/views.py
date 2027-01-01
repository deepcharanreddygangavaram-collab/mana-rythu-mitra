"""
Views for the Mana Rythu Mitra Farm Equipment Rental module (Phase 2).

Handles:
- Renter OTP registration & login (strictly reusing Phase 1 otp_service & sms_service)
- Role & session isolation separate from farmers and buyers/traders
- Owner dashboard with approval status & equipment stats
- Equipment CRUD with Pillow image content validation & active-booking edit lock hook
- BlockedSlot availability management (block/unblock morning/afternoon slots)

Phase 2 boundary:
No farmer search, pricing calculation, or booking creation views are included yet.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render

from farmers.models import Farmer, FarmerCrop
from farmers.services import geocoding_service, otp_service
from farmers.translations import (
    SUPPORTED_LANGUAGES,
    SUPPORTED_LANGUAGE_NAMES,
    VALID_ROLES,
    get_language_native,
    get_translations,
    normalize_language,
)

from .models import BlockedSlot, Equipment, EquipmentReview, RentalBooking, Renter
from .services import notifications, pricing
from .services.image_validation import validate_equipment_photo

VALID_CATEGORIES = {choice[0] for choice in Equipment.CATEGORY_CHOICES}
VALID_PRICE_UNITS = {choice[0] for choice in Equipment.PRICE_UNIT_CHOICES}
VALID_SLOTS = {choice[0] for choice in BlockedSlot.SLOT_CHOICES}

CATEGORY_LABEL_KEYS = {
    "tractor": "equip_cat_tractor",
    "rotavator": "equip_cat_rotavator",
    "cultivator": "equip_cat_cultivator",
    "seed_drill": "equip_cat_seed_drill",
    "harvester": "equip_cat_harvester",
    "paddy_transplanter": "equip_cat_paddy_transplanter",
    "sprayer": "equip_cat_sprayer",
    "thresher": "equip_cat_thresher",
    "other": "equip_cat_other",
}


def _get_session_language(request) -> str:
    lang_param = request.GET.get("lang", "").strip()
    if lang_param in SUPPORTED_LANGUAGE_NAMES:
        request.session["active_language"] = lang_param
        return lang_param
    saved = request.session.get("active_language")
    if saved in SUPPORTED_LANGUAGE_NAMES:
        return saved
    return "English"


def _clear_renter_otp_session(request) -> None:
    for key in (
        "renter_otp_mobile",
        "renter_otp_action",
        "renter_otp_name",
        "renter_otp_id",
        "renter_pending",
        "renter_otp_dev_preview",
        "renter_otp_notice",
        "renter_otp_resend_error",
    ):
        request.session.pop(key, None)


def _clear_renter_auth_session(request) -> None:
    for key in (
        "renter_id",
        "renter_name",
        "renter_mobile",
    ):
        request.session.pop(key, None)


def _get_authenticated_renter(request):
    """
    Validate that the current session belongs to an authenticated Renter and
    does not conflict with a farmer or trader role.
    Returns (renter, redirect_or_forbidden_response).
    """
    selected_role = request.session.get("selected_role")
    if selected_role in ("farmer", "trader"):
        return None, redirect("auth_options")

    renter_id = request.session.get("renter_id")
    if not renter_id:
        return None, redirect("renter_login")

    renter = Renter.objects.filter(id=renter_id).first()
    if not renter:
        _clear_renter_auth_session(request)
        return None, redirect("renter_login")

    return renter, None


def _translated_categories(tr: dict) -> list[tuple[str, str]]:
    return [
        (code, tr.get(CATEGORY_LABEL_KEYS[code], label))
        for code, label in Equipment.CATEGORY_CHOICES
    ]


def _translated_slots(tr: dict) -> list[tuple[str, str]]:
    return [
        ("morning", tr["avail_slot_morning"]),
        ("afternoon", tr["avail_slot_afternoon"]),
    ]


def _parse_non_negative_decimal(raw_value: str) -> Decimal | None:
    if raw_value == "":
        return Decimal("0.00")
    try:
        val = Decimal(raw_value)
    except (InvalidOperation, ValueError):
        return None
    if val < 0:
        return None
    return val.quantize(Decimal("0.01"))


def _base_context(request, active_language: str, tr: dict, **extra) -> dict:
    ctx = {
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "supported_languages": SUPPORTED_LANGUAGES,
        "tr": tr,
    }
    ctx.update(extra)
    return ctx


# ---------------------------------------------------------------------------
# Renter Registration & Login (OTP via Phase 1 otp_service)
# ---------------------------------------------------------------------------

def renter_register(request):
    if request.session.get("selected_role") in ("farmer", "trader"):
        return redirect("auth_options")

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        mobile = request.POST.get("mobile", "").strip()
        state = request.POST.get("state", "").strip()
        district = request.POST.get("district", "").strip()
        village = request.POST.get("village", "").strip()
        radius_raw = request.POST.get("service_radius_km", "15").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()
        pref_lang = normalize_language(
            request.POST.get("preferred_language", active_language),
            default=active_language,
        )
        posted_lang = normalize_language(
            request.POST.get("active_language", active_language),
            default=active_language,
        )
        request.session["active_language"] = posted_lang
        request.session["selected_role"] = "renter"
        tr = get_translations(posted_lang)

        ctx = _base_context(
            request,
            posted_lang,
            tr,
            form_name=name,
            form_mobile=mobile,
            form_state=state,
            form_district=district,
            form_village=village,
            form_radius=radius_raw,
            form_latitude=lat_str,
            form_longitude=lon_str,
            form_preferred_language=pref_lang,
        )

        if not (name and len(mobile) == 10 and mobile.isdigit() and state and district and village):
            ctx["error"] = tr["renter_err_required"]
            return render(request, "rentals/renter_register.html", ctx, status=400)

        try:
            radius_val = Decimal(radius_raw)
        except (InvalidOperation, ValueError):
            ctx["error"] = tr["renter_err_radius"]
            return render(request, "rentals/renter_register.html", ctx, status=400)

        if radius_val < Decimal("1") or radius_val > Decimal("500"):
            ctx["error"] = tr["renter_err_radius"]
            return render(request, "rentals/renter_register.html", ctx, status=400)

        lat_val = None
        lon_val = None
        if lat_str or lon_str:
            is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
            if not is_valid:
                ctx["error"] = tr["renter_err_coords"]
                return render(request, "rentals/renter_register.html", ctx, status=400)
            lat_val = Decimal(str(f_lat)).quantize(Decimal("0.000001"))
            lon_val = Decimal(str(f_lon)).quantize(Decimal("0.000001"))

        if Renter.objects.filter(mobile=mobile).exists():
            ctx["error"] = tr["renter_err_exists"]
            ctx["already_registered"] = True
            return render(request, "rentals/renter_register.html", ctx, status=400)

        otp_result = otp_service.issue_otp(
            mobile,
            purpose="renter_register",
            language=posted_lang,
            client_ip=otp_service.extract_client_ip(request),
        )
        if not otp_result["success"]:
            status_code = 429 if otp_result.get("error_code") in ("cooldown", "rate_limited") else 503
            ctx["error"] = otp_result["message"]
            return render(request, "rentals/renter_register.html", ctx, status=status_code)

        # Never accept approval_status from POST — always created as 'pending'
        _clear_renter_otp_session(request)
        request.session["renter_pending"] = {
            "name": name,
            "mobile": mobile,
            "state": state,
            "district": district,
            "village": village,
            "latitude": str(lat_val) if lat_val is not None else None,
            "longitude": str(lon_val) if lon_val is not None else None,
            "service_radius_km": str(radius_val.quantize(Decimal("0.01"))),
            "preferred_language": pref_lang,
        }
        request.session["renter_otp_mobile"] = mobile
        request.session["renter_otp_name"] = name
        request.session["renter_otp_action"] = "register"
        if settings.DEBUG and otp_result.get("is_development_mode"):
            request.session["renter_otp_dev_preview"] = otp_result.get("dev_otp")

        return redirect("renter_verify_otp")

    prefill_mobile = request.GET.get("mobile", "").strip()
    return render(
        request,
        "rentals/renter_register.html",
        _base_context(
            request,
            active_language,
            tr,
            form_mobile=prefill_mobile,
            form_radius="15",
            form_preferred_language=active_language,
        ),
    )


def renter_login(request):
    if request.session.get("selected_role") in ("farmer", "trader"):
        return redirect("auth_options")

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method == "POST":
        mobile = request.POST.get("mobile", "").strip()
        posted_lang = normalize_language(
            request.POST.get("active_language", active_language),
            default=active_language,
        )
        request.session["active_language"] = posted_lang
        request.session["selected_role"] = "renter"
        tr = get_translations(posted_lang)

        ctx = _base_context(request, posted_lang, tr, entered_mobile=mobile)

        if not (len(mobile) == 10 and mobile.isdigit()):
            ctx["error"] = tr["login_err_mobile"]
            return render(request, "rentals/renter_login.html", ctx, status=400)

        renter = Renter.objects.filter(mobile=mobile).first()
        if not renter:
            ctx["error"] = tr["renter_err_not_reg"]
            ctx["not_registered"] = True
            return render(request, "rentals/renter_login.html", ctx, status=400)

        otp_result = otp_service.issue_otp(
            mobile,
            purpose="renter_login",
            language=posted_lang,
            client_ip=otp_service.extract_client_ip(request),
        )
        if not otp_result["success"]:
            status_code = 429 if otp_result.get("error_code") in ("cooldown", "rate_limited") else 503
            ctx["error"] = otp_result["message"]
            return render(request, "rentals/renter_login.html", ctx, status=status_code)

        _clear_renter_otp_session(request)
        request.session["renter_otp_mobile"] = mobile
        request.session["renter_otp_name"] = renter.name
        request.session["renter_otp_id"] = renter.id
        request.session["renter_otp_action"] = "login"
        if settings.DEBUG and otp_result.get("is_development_mode"):
            request.session["renter_otp_dev_preview"] = otp_result.get("dev_otp")

        return redirect("renter_verify_otp")

    prefill_mobile = request.GET.get("mobile", "").strip()
    return render(
        request,
        "rentals/renter_login.html",
        _base_context(request, active_language, tr, entered_mobile=prefill_mobile),
    )


def renter_verify_otp(request):
    if request.session.get("selected_role") in ("farmer", "trader"):
        return redirect("auth_options")

    otp_mobile = request.session.get("renter_otp_mobile")
    otp_action = request.session.get("renter_otp_action", "login")
    purpose = "renter_register" if otp_action == "register" else "renter_login"
    owner_name = request.session.get("renter_otp_name", "")
    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if not otp_mobile:
        return redirect("auth_options")

    masked_mobile = otp_service.mask_mobile(otp_mobile)
    demo_otp = request.session.get("renter_otp_dev_preview") if settings.DEBUG else None
    notice = request.session.pop("renter_otp_notice", None)
    resend_error = request.session.pop("renter_otp_resend_error", None)

    if request.method == "POST":
        entered_otp = request.POST.get("otp", "").strip()
        result = otp_service.verify_otp_code(
            mobile=otp_mobile,
            purpose=purpose,
            entered_otp=entered_otp,
            language=active_language,
        )

        if result["success"]:
            if otp_action == "register":
                pending = request.session.get("renter_pending")
                if not pending or pending.get("mobile") != otp_mobile:
                    _clear_renter_otp_session(request)
                    return redirect("renter_register")

                try:
                    with transaction.atomic():
                        renter = Renter.objects.create(
                            name=pending["name"],
                            mobile=pending["mobile"],
                            state=pending["state"],
                            district=pending["district"],
                            village=pending["village"],
                            latitude=Decimal(pending["latitude"]) if pending.get("latitude") else None,
                            longitude=Decimal(pending["longitude"]) if pending.get("longitude") else None,
                            service_radius_km=Decimal(pending["service_radius_km"]),
                            preferred_language=pending.get("preferred_language", active_language),
                            approval_status="pending",  # Hardcoded: owners cannot self-approve
                        )
                except IntegrityError:
                    _clear_renter_otp_session(request)
                    return render(
                        request,
                        "rentals/renter_register.html",
                        _base_context(
                            request,
                            active_language,
                            tr,
                            error=tr["renter_err_exists"],
                            already_registered=True,
                            form_mobile=otp_mobile,
                        ),
                        status=400,
                    )
            else:
                renter_id = request.session.get("renter_otp_id")
                renter = (
                    Renter.objects.filter(id=renter_id, mobile=otp_mobile).first()
                    if renter_id
                    else Renter.objects.filter(mobile=otp_mobile).first()
                )
                if not renter:
                    _clear_renter_otp_session(request)
                    return redirect("renter_login")

            _clear_renter_otp_session(request)
            request.session.cycle_key()
            request.session["selected_role"] = "renter"
            request.session["renter_id"] = renter.id
            request.session["renter_name"] = renter.name
            request.session["renter_mobile"] = renter.mobile
            request.session["active_language"] = normalize_language(renter.preferred_language, default=active_language)
            return redirect("renter_dashboard")

        if result.get("error_code") in ("expired", "max_attempts", "not_found"):
            request.session.pop("renter_otp_dev_preview", None)
            demo_otp = None

        return render(
            request,
            "rentals/renter_verify_otp.html",
            _base_context(
                request,
                active_language,
                tr,
                otp_action=otp_action,
                masked_mobile=masked_mobile,
                owner_name=owner_name,
                demo_otp=demo_otp if settings.DEBUG else None,
                error=result["message"],
            ),
            status=400,
        )

    return render(
        request,
        "rentals/renter_verify_otp.html",
        _base_context(
            request,
            active_language,
            tr,
            otp_action=otp_action,
            masked_mobile=masked_mobile,
            owner_name=owner_name,
            demo_otp=demo_otp if settings.DEBUG else None,
            notice=notice,
            error=resend_error,
        ),
    )


def renter_resend_otp(request):
    if request.method != "POST":
        return redirect("renter_verify_otp")

    otp_mobile = request.session.get("renter_otp_mobile")
    otp_action = request.session.get("renter_otp_action", "login")
    if not otp_mobile:
        return redirect("auth_options")

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    purpose = "renter_register" if otp_action == "register" else "renter_login"

    otp_result = otp_service.issue_otp(
        otp_mobile,
        purpose=purpose,
        language=active_language,
        client_ip=otp_service.extract_client_ip(request),
    )
    if not otp_result["success"]:
        request.session["renter_otp_resend_error"] = otp_result["message"]
        if otp_result.get("error_code") in ("sms_not_configured", "sms_delivery_failed"):
            request.session.pop("renter_otp_dev_preview", None)
        return redirect("renter_verify_otp")

    if settings.DEBUG and otp_result.get("is_development_mode"):
        request.session["renter_otp_dev_preview"] = otp_result.get("dev_otp")
    else:
        request.session.pop("renter_otp_dev_preview", None)
    request.session["renter_otp_notice"] = tr["otp_resent_notice"]
    return redirect("renter_verify_otp")


def renter_logout(request):
    _clear_renter_otp_session(request)
    _clear_renter_auth_session(request)
    if request.session.get("selected_role") not in VALID_ROLES:
        request.session["selected_role"] = "renter"
    return redirect("auth_options")


# ---------------------------------------------------------------------------
# Owner Dashboard & Equipment Management
# ---------------------------------------------------------------------------

def renter_dashboard(request):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    equip_qs = renter.equipment.all()
    total_equipment = equip_qs.count()
    active_equipment = equip_qs.filter(is_active=True).count()
    recent_equipment = equip_qs[:5]

    bookings_qs = RentalBooking.objects.filter(equipment__renter=renter)
    pending_bookings = bookings_qs.filter(status="requested").count()
    accepted_bookings = bookings_qs.filter(status__in=("accepted", "in_progress")).count()
    completed_bookings = bookings_qs.filter(status="completed").count()

    return render(
        request,
        "rentals/renter_dashboard.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            total_equipment=total_equipment,
            active_equipment=active_equipment,
            pending_bookings=pending_bookings,
            accepted_bookings=accepted_bookings,
            completed_bookings=completed_bookings,
            recent_equipment=recent_equipment,
            category_label_keys=CATEGORY_LABEL_KEYS,
        ),
    )


def renter_equipment_list(request):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    equipment_items = list(
        renter.equipment.annotate(
            avg_rating=Avg("reviews__rating"),
            review_count=Count("reviews"),
        )
    )
    for item in equipment_items:
        item.category_label = tr.get(CATEGORY_LABEL_KEYS.get(item.category, ""), item.get_category_display())
        item.blocked_count = item.blocked_slots.count()
        item.avg_rating_display = f"{item.avg_rating:.1f}" if item.avg_rating is not None else None
        item.review_count_text = tr["rev_review_count"].format(count=item.review_count)

    notice = request.session.pop("renter_equip_notice", None)
    error = request.session.pop("renter_equip_error", None)

    return render(
        request,
        "rentals/equipment_list.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            equipment_items=equipment_items,
            notice=notice,
            error=error,
        ),
    )


def _extract_and_validate_equipment_form(request, tr: dict, existing_equipment: Equipment | None = None):
    """Validate equipment POST fields and optional uploaded image with Pillow."""
    category = request.POST.get("category", "").strip()
    name = request.POST.get("name", "").strip()
    hp_raw = request.POST.get("horsepower", "").strip()
    price_unit = request.POST.get("price_unit", "per_acre").strip()
    rental_rate_raw = request.POST.get("rental_rate", "").strip()
    hours_per_acre_raw = request.POST.get("hours_per_acre", "").strip()
    min_charge_raw = request.POST.get("minimum_charge", "0").strip()
    free_km_raw = request.POST.get("free_travel_km", "0").strip()
    rate_per_km_raw = request.POST.get("additional_rate_per_km", "0").strip()
    operator_included = request.POST.get("operator_included") == "on"
    operator_charge_raw = request.POST.get("operator_charge_per_job", "0").strip()
    fuel_included = request.POST.get("fuel_included") == "on"
    fuel_charge_raw = request.POST.get("fuel_charge_per_acre", "0").strip()
    is_active = request.POST.get("is_active") == "on"
    uploaded_photo = request.FILES.get("photo")

    form_data = {
        "category": category,
        "name": name,
        "horsepower": hp_raw,
        "price_unit": price_unit,
        "rental_rate": rental_rate_raw,
        "hours_per_acre": hours_per_acre_raw,
        "minimum_charge": min_charge_raw,
        "free_travel_km": free_km_raw,
        "additional_rate_per_km": rate_per_km_raw,
        "operator_included": operator_included,
        "operator_charge_per_job": operator_charge_raw,
        "fuel_included": fuel_included,
        "fuel_charge_per_acre": fuel_charge_raw,
        "is_active": is_active,
    }

    if category not in VALID_CATEGORIES:
        return None, form_data, tr["equip_err_category"]

    if not name:
        return None, form_data, tr["equip_err_name"]

    horsepower = None
    if hp_raw:
        if not hp_raw.isdigit() or int(hp_raw) <= 0:
            return None, form_data, tr["equip_err_hp"]
        horsepower = int(hp_raw)

    if price_unit not in VALID_PRICE_UNITS:
        price_unit = "per_acre"

    try:
        rental_rate = Decimal(rental_rate_raw)
        if rental_rate <= 0:
            return None, form_data, tr["equip_err_rate"]
        rental_rate = rental_rate.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None, form_data, tr["equip_err_rate"]

    hours_per_acre = None
    if price_unit == "per_hour":
        try:
            hours_per_acre = Decimal(hours_per_acre_raw)
            if hours_per_acre <= 0:
                return None, form_data, tr["equip_err_hours_per_acre"]
            hours_per_acre = hours_per_acre.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            return None, form_data, tr["equip_err_hours_per_acre"]
    elif hours_per_acre_raw:
        try:
            val = Decimal(hours_per_acre_raw)
            if val <= 0:
                return None, form_data, tr["equip_err_hours_per_acre"]
            hours_per_acre = val.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            return None, form_data, tr["equip_err_hours_per_acre"]

    min_charge = _parse_non_negative_decimal(min_charge_raw)
    free_km = _parse_non_negative_decimal(free_km_raw)
    rate_per_km = _parse_non_negative_decimal(rate_per_km_raw)
    operator_charge = Decimal("0.00") if operator_included else _parse_non_negative_decimal(operator_charge_raw)
    fuel_charge = Decimal("0.00") if fuel_included else _parse_non_negative_decimal(fuel_charge_raw)

    if None in (min_charge, free_km, rate_per_km, operator_charge, fuel_charge):
        return None, form_data, tr["equip_err_charge"]

    # Validate active-booking edit lock if editing
    if existing_equipment and existing_equipment.has_active_bookings():
        changed_critical = (
            existing_equipment.category != category
            or existing_equipment.price_unit != price_unit
            or existing_equipment.rental_rate != rental_rate
            or existing_equipment.hours_per_acre != hours_per_acre
            or existing_equipment.minimum_charge != min_charge
            or existing_equipment.free_travel_km != free_km
            or existing_equipment.additional_rate_per_km != rate_per_km
            or existing_equipment.operator_included != operator_included
            or existing_equipment.operator_charge_per_job != operator_charge
            or existing_equipment.fuel_included != fuel_included
            or existing_equipment.fuel_charge_per_acre != fuel_charge
            or (existing_equipment.is_active and not is_active)
        )
        if changed_critical:
            return None, form_data, tr["renter_err_active_booking"]

    safe_photo = None
    if uploaded_photo is not None:
        is_valid, safe_photo, err_key = validate_equipment_photo(uploaded_photo)
        if not is_valid:
            return None, form_data, tr[err_key]

    cleaned = {
        "category": category,
        "name": name,
        "horsepower": horsepower,
        "price_unit": price_unit,
        "rental_rate": rental_rate,
        "hours_per_acre": hours_per_acre,
        "minimum_charge": min_charge,
        "free_travel_km": free_km,
        "additional_rate_per_km": rate_per_km,
        "operator_included": operator_included,
        "operator_charge_per_job": operator_charge,
        "fuel_included": fuel_included,
        "fuel_charge_per_acre": fuel_charge,
        "is_active": is_active,
        "photo": safe_photo,
    }
    return cleaned, form_data, None


def renter_equipment_add(request):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    categories = _translated_categories(tr)

    if request.method == "POST":
        cleaned, form_data, error = _extract_and_validate_equipment_form(request, tr)
        if error:
            return render(
                request,
                "rentals/equipment_form.html",
                _base_context(
                    request,
                    active_language,
                    tr,
                    renter=renter,
                    categories=categories,
                    form_data=form_data,
                    is_edit=False,
                    error=error,
                ),
                status=400,
            )

        photo_file = cleaned.pop("photo")
        equipment = Equipment(renter=renter, **cleaned)
        if photo_file is not None:
            equipment.photo = photo_file
        equipment.full_clean()
        equipment.save()

        request.session["renter_equip_notice"] = tr["equip_saved_notice"]
        return redirect("renter_equipment_list")

    default_data = {
        "price_unit": "per_acre",
        "minimum_charge": "0.00",
        "free_travel_km": "0.00",
        "additional_rate_per_km": "0.00",
        "operator_included": True,
        "operator_charge_per_job": "0.00",
        "fuel_included": True,
        "fuel_charge_per_acre": "0.00",
        "is_active": True,
    }
    return render(
        request,
        "rentals/equipment_form.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            categories=categories,
            form_data=default_data,
            is_edit=False,
        ),
    )


def renter_equipment_edit(request, equipment_id: int):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    equipment = Equipment.objects.filter(id=equipment_id).first()
    if not equipment:
        return get_object_or_404(Equipment, id=equipment_id, renter=renter)
    if equipment.renter_id != renter.id:
        active_language = _get_session_language(request)
        return HttpResponseForbidden(get_translations(active_language)["renter_err_permission"])

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    categories = _translated_categories(tr)

    if request.method == "POST":
        cleaned, form_data, error = _extract_and_validate_equipment_form(
            request, tr, existing_equipment=equipment
        )
        if error:
            return render(
                request,
                "rentals/equipment_form.html",
                _base_context(
                    request,
                    active_language,
                    tr,
                    renter=renter,
                    equipment=equipment,
                    categories=categories,
                    form_data=form_data,
                    is_edit=True,
                    error=error,
                ),
                status=400,
            )

        photo_file = cleaned.pop("photo")
        for field, value in cleaned.items():
            setattr(equipment, field, value)
        if photo_file is not None:
            equipment.photo = photo_file
        equipment.full_clean()
        equipment.save()

        request.session["renter_equip_notice"] = tr["equip_saved_notice"]
        return redirect("renter_equipment_list")

    form_data = {
        "category": equipment.category,
        "name": equipment.name,
        "horsepower": str(equipment.horsepower) if equipment.horsepower is not None else "",
        "price_unit": equipment.price_unit,
        "rental_rate": str(equipment.rental_rate),
        "hours_per_acre": str(equipment.hours_per_acre) if equipment.hours_per_acre is not None else "",
        "minimum_charge": str(equipment.minimum_charge),
        "free_travel_km": str(equipment.free_travel_km),
        "additional_rate_per_km": str(equipment.additional_rate_per_km),
        "operator_included": equipment.operator_included,
        "operator_charge_per_job": str(equipment.operator_charge_per_job),
        "fuel_included": equipment.fuel_included,
        "fuel_charge_per_acre": str(equipment.fuel_charge_per_acre),
        "is_active": equipment.is_active,
    }
    return render(
        request,
        "rentals/equipment_form.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            equipment=equipment,
            categories=categories,
            form_data=form_data,
            is_edit=True,
        ),
    )


def renter_equipment_toggle(request, equipment_id: int):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("renter_equipment_list")

    equipment = get_object_or_404(Equipment, id=equipment_id)
    if equipment.renter_id != renter.id:
        return HttpResponseForbidden(tr["renter_err_permission"])

    if equipment.is_active and equipment.has_active_bookings():
        request.session["renter_equip_error"] = tr["renter_err_active_booking"]
        return redirect("renter_equipment_list")

    equipment.is_active = not equipment.is_active
    equipment.save(update_fields=["is_active", "updated_at"])
    request.session["renter_equip_notice"] = tr["equip_status_updated"]
    return redirect("renter_equipment_list")


def renter_equipment_availability(request, equipment_id: int):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    equipment = get_object_or_404(Equipment, id=equipment_id)
    if equipment.renter_id != renter.id:
        return HttpResponseForbidden(tr["renter_err_permission"])

    error = None
    notice = request.session.pop("renter_avail_notice", None)

    if request.method == "POST":
        date_str = request.POST.get("date", "").strip()
        slot = request.POST.get("slot", "").strip()

        parsed_date = None
        try:
            parsed_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            error = tr["avail_err_date"]

        if not error and parsed_date < date.today():
            error = tr["avail_err_date"]
        elif not error and slot not in VALID_SLOTS:
            error = tr["avail_err_slot"]

        if not error:
            try:
                with transaction.atomic():
                    Equipment.objects.select_for_update().get(id=equipment.id)
                    BlockedSlot.objects.create(
                        equipment=equipment,
                        date=parsed_date,
                        slot=slot,
                    )
                request.session["renter_avail_notice"] = tr["avail_blocked_notice"]
                return redirect("renter_equipment_availability", equipment_id=equipment.id)
            except IntegrityError:
                error = tr["avail_err_duplicate"]

    blocked_slots = list(equipment.blocked_slots.all())
    for b in blocked_slots:
        b.slot_label = tr["avail_slot_morning"] if b.slot == "morning" else tr["avail_slot_afternoon"]

    return render(
        request,
        "rentals/equipment_availability.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            equipment=equipment,
            blocked_slots=blocked_slots,
            slot_choices=_translated_slots(tr),
            today_iso=date.today().isoformat(),
            error=error,
            notice=notice,
        ),
        status=400 if error else 200,
    )


def renter_unblock_slot(request, equipment_id: int, slot_id: int):
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("renter_equipment_availability", equipment_id=equipment_id)

    equipment = get_object_or_404(Equipment, id=equipment_id)
    if equipment.renter_id != renter.id:
        return HttpResponseForbidden(tr["renter_err_permission"])

    blocked = get_object_or_404(BlockedSlot, id=slot_id, equipment=equipment)
    blocked.delete()
    request.session["renter_avail_notice"] = tr["avail_unblocked_notice"]
    return redirect("renter_equipment_availability", equipment_id=equipment.id)


# ---------------------------------------------------------------------------
# Phase 3: Farmer Equipment Search & Server-Side Round-Trip Pricing
# ---------------------------------------------------------------------------

MAX_SEARCH_ACRES = Decimal("1000.00")


def _get_authenticated_farmer(request):
    """
    Validate that the current session belongs to an authenticated Farmer and
    does not conflict with a trader or renter session.
    """
    selected_role = request.session.get("selected_role")
    if selected_role in ("trader", "renter"):
        return None, redirect("auth_options")
    farmer_id = request.session.get("farmer_id")
    if not farmer_id:
        return None, redirect("login_farmer")
    farmer = Farmer.objects.filter(id=farmer_id).first()
    if not farmer:
        return None, redirect("login_farmer")
    return farmer, None


def _build_crop_prefill_options(farmer: Farmer) -> list[dict]:
    """
    Return the farmer's registered crops with area converted to acres
    (1 hectare = 2.471 acres) for optional search acreage prefill.
    """
    options: list[dict] = []
    for crop in FarmerCrop.objects.filter(farmer=farmer, land_area__isnull=False).order_by("-created_date"):
        if crop.land_area <= 0:
            continue
        if crop.area_unit == "Hectares":
            acres_val = pricing.hectares_to_acres(crop.land_area)
        else:
            acres_val = pricing.money(crop.land_area)
        options.append({
            "id": crop.id,
            "crop_name": crop.crop_name,
            "original_area": f"{crop.land_area:.2f}",
            "original_unit": crop.area_unit,
            "acres": f"{acres_val:.2f}",
        })
    return options


def farmer_rental_save_location(request):
    """
    Save pinned farm coordinates from the Leaflet map picker on the rental search page
    after server-side coordinate validation.
    """
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("farmer_rental_service")

    lat_str = request.POST.get("latitude", "").strip()
    lon_str = request.POST.get("longitude", "").strip()
    is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
    if not is_valid:
        request.session["rental_search_error"] = tr["rent_search_err_loc"]
        return redirect("farmer_rental_service")

    farmer.latitude = Decimal(str(f_lat)).quantize(Decimal("0.000001"))
    farmer.longitude = Decimal(str(f_lon)).quantize(Decimal("0.000001"))
    farmer.save(update_fields=["latitude", "longitude"])
    request.session["farmer_latitude"] = str(farmer.latitude)
    request.session["farmer_longitude"] = str(farmer.longitude)
    request.session["rental_search_notice"] = tr["rent_search_loc_saved_notice"]
    return redirect("farmer_rental_service")


def farmer_rental_search(request):
    """
    Phase 3 farmer equipment discovery page at `/dashboard/rental-service/`.

    Enforces:
    - Authenticated farmer session only
    - Saved farm coordinates required before searching (shows Leaflet pin form if missing)
    - Approved renter + active equipment + category + Haversine service radius filtering
    - Excludes BlockedSlot conflicts and any future accepted/in-progress booking conflicts
    - Pure Decimal server-side pricing with ROUND-TRIP travel charges
    - Sorted by lowest estimated total, then shortest distance
    - Privacy: never exposes farmer exact address/coordinates or owner phone/coordinates
    """
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    categories = _translated_categories(tr)
    slot_choices = _translated_slots(tr)
    crop_options = _build_crop_prefill_options(farmer)

    notice = request.session.pop("rental_search_notice", None)
    error = request.session.pop("rental_search_error", None)

    today_val = date.today()
    selected_category = request.GET.get("category", "").strip()
    selected_crop_id = request.GET.get("crop_id", "").strip()
    acres_raw = request.GET.get("acres", "").strip()
    date_str = request.GET.get("date", "").strip()
    selected_slot = request.GET.get("slot", "morning").strip()

    # Prefill acreage from selected crop (or most recent crop when no search submitted yet)
    search_submitted = any(k in request.GET for k in ("category", "acres", "date", "slot"))
    if not acres_raw and not search_submitted and crop_options:
        acres_raw = crop_options[0]["acres"]
        selected_crop_id = str(crop_options[0]["id"])
    elif not acres_raw and selected_crop_id:
        for opt in crop_options:
            if str(opt["id"]) == selected_crop_id:
                acres_raw = opt["acres"]
                break

    if not date_str:
        date_str = today_val.isoformat()

    results = []
    if farmer.has_location and search_submitted:
        # Validate inputs strictly on the server
        if selected_category not in VALID_CATEGORIES:
            error = tr["equip_err_category"]
        else:
            try:
                acres_val = Decimal(acres_raw)
                if acres_val <= 0 or acres_val > MAX_SEARCH_ACRES:
                    error = tr["rent_search_err_acres"]
            except (InvalidOperation, ValueError):
                error = tr["rent_search_err_acres"]

        parsed_date = None
        if not error:
            try:
                parsed_date = datetime.strptime(date_str, "%Y-%m-%d").date()
                if parsed_date < today_val:
                    error = tr["avail_err_date"]
            except ValueError:
                error = tr["avail_err_date"]

        if not error and selected_slot not in VALID_SLOTS:
            error = tr["avail_err_slot"]

        if not error:
            candidates = (
                Equipment.objects
                .select_related("renter")
                .annotate(
                    avg_rating=Avg("reviews__rating"),
                    review_count=Count("reviews"),
                )
                .filter(
                    is_active=True,
                    category=selected_category,
                    renter__approval_status="approved",
                    renter__latitude__isnull=False,
                    renter__longitude__isnull=False,
                )
            )

            blocked_ids = set(
                BlockedSlot.objects
                .filter(date=parsed_date, slot=selected_slot)
                .values_list("equipment_id", flat=True)
            )

            for eq in candidates:
                if eq.id in blocked_ids:
                    continue

                # Forward-compatible Phase 4 conflict check
                bookings_rel = getattr(eq, "bookings", None)
                if bookings_rel is not None and bookings_rel.filter(
                    date=parsed_date,
                    slot=selected_slot,
                    status__in=("accepted", "in_progress"),
                ).exists():
                    continue

                distance_km = geocoding_service.haversine_distance(
                    farmer.latitude,
                    farmer.longitude,
                    eq.renter.latitude,
                    eq.renter.longitude,
                )
                if distance_km is None:
                    continue

                distance_dec = Decimal(str(distance_km))
                if distance_dec > eq.renter.service_radius_km:
                    continue

                quote = pricing.calculate_equipment_quote(
                    equipment=eq,
                    acres=acres_val,
                    one_way_distance_km=distance_dec,
                )

                travel_detail = (
                    tr["rent_search_travel_free"].format(free=f"{quote['free_travel_km']:.2f}")
                    if quote["billable_travel_km"] <= 0
                    else tr["rent_search_travel_detail"].format(
                        rt=f"{quote['round_trip_distance_km']:.2f}",
                        free=f"{quote['free_travel_km']:.2f}",
                        bill=f"{quote['billable_travel_km']:.2f}",
                        rate=f"{quote['rate_per_km']:.2f}",
                    )
                )

                recent_reviews = list(
                    eq.reviews.select_related("farmer")
                    .only("rating", "feedback", "created_at", "farmer__name")[:3]
                )
                results.append({
                    "equipment": eq,
                    "category_label": tr.get(CATEGORY_LABEL_KEYS.get(eq.category, ""), eq.get_category_display()),
                    "owner_name": eq.renter.name,
                    "owner_location": eq.renter.general_location,
                    "quote": quote,
                    "travel_detail": travel_detail,
                    "avg_rating": f"{eq.avg_rating:.1f}" if eq.avg_rating is not None else None,
                    "review_count": eq.review_count,
                    "review_count_text": tr["rev_review_count"].format(count=eq.review_count),
                    "recent_reviews": recent_reviews,
                })

            # Sort by lowest total estimated price, then shortest distance
            results.sort(key=lambda r: (r["quote"]["final_total"], r["quote"]["one_way_distance_km"]))

    results_count_text = tr["rent_search_results_count"].format(count=len(results))

    return render(
        request,
        "rentals/farmer_equipment_search.html",
        _base_context(
            request,
            active_language,
            tr,
            farmer=farmer,
            categories=categories,
            slot_choices=slot_choices,
            crop_options=crop_options,
            selected_category=selected_category,
            selected_crop_id=selected_crop_id,
            acres_raw=acres_raw,
            date_str=date_str,
            selected_slot=selected_slot,
            today_iso=today_val.isoformat(),
            search_submitted=search_submitted,
            results=results,
            results_count_text=results_count_text,
            notice=notice,
            error=error,
        ),
    )


# ---------------------------------------------------------------------------
# Phase 4: Rental Booking System (Atomic Acceptance, Privacy, SMS Hooks)
# ---------------------------------------------------------------------------

BOOKING_STATUS_LABEL_KEYS = {
    "requested": "book_status_requested",
    "accepted": "book_status_accepted",
    "in_progress": "book_status_in_progress",
    "completed": "book_status_completed",
    "declined": "book_status_declined",
    "cancelled": "book_status_cancelled",
}

VALID_BOOKING_STATUSES = set(BOOKING_STATUS_LABEL_KEYS.keys())


def _annotate_booking(booking: RentalBooking, tr: dict) -> RentalBooking:
    booking.status_label = tr.get(BOOKING_STATUS_LABEL_KEYS.get(booking.status, ""), booking.get_status_display())
    booking.work_type_label = tr.get(CATEGORY_LABEL_KEYS.get(booking.work_type, ""), booking.get_work_type_display())
    booking.slot_label = tr["avail_slot_morning"] if booking.slot == "morning" else tr["avail_slot_afternoon"]
    booking.breakdown = booking.price_breakdown or {}
    try:
        booking.existing_review = booking.review
    except EquipmentReview.DoesNotExist:
        booking.existing_review = None
    booking.can_farmer_review = (booking.status == "completed" and booking.existing_review is None)
    return booking


def _status_tabs(tr: dict) -> list[tuple[str, str]]:
    return [
        ("all", tr["book_tab_all"]),
        ("requested", tr["book_status_requested"]),
        ("accepted", tr["book_status_accepted"]),
        ("in_progress", tr["book_status_in_progress"]),
        ("completed", tr["book_status_completed"]),
        ("declined", tr["book_status_declined"]),
        ("cancelled", tr["book_status_cancelled"]),
    ]


def farmer_book_equipment(request, equipment_id: int):
    """
    Create a RentalBooking request strictly server-side:
    - Revalidates farmer session, eligibility, location, radius, slot, and blocked status
    - Prevents self-booking (matching mobile) and duplicate active requests
    - Recalculates quote server-side (never trusts browser-submitted prices/totals/distance)
    - Dispatches failure-safe SMS notification outside the DB transaction
    """
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("farmer_rental_service")

    if not farmer.has_location:
        request.session["rental_search_error"] = tr["rent_search_err_loc"]
        return redirect("farmer_rental_service")

    acres_raw = request.POST.get("acres", "").strip()
    date_str = request.POST.get("date", "").strip()
    slot = request.POST.get("slot", "").strip()

    try:
        acres_val = Decimal(acres_raw)
        if acres_val <= 0 or acres_val > MAX_SEARCH_ACRES:
            request.session["rental_search_error"] = tr["rent_search_err_acres"]
            return redirect("farmer_rental_service")
        acres_val = pricing.money(acres_val)
    except (InvalidOperation, ValueError):
        request.session["rental_search_error"] = tr["rent_search_err_acres"]
        return redirect("farmer_rental_service")

    try:
        parsed_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        if parsed_date < date.today():
            request.session["rental_search_error"] = tr["avail_err_date"]
            return redirect("farmer_rental_service")
    except ValueError:
        request.session["rental_search_error"] = tr["avail_err_date"]
        return redirect("farmer_rental_service")

    if slot not in VALID_SLOTS:
        request.session["rental_search_error"] = tr["avail_err_slot"]
        return redirect("farmer_rental_service")

    equipment = Equipment.objects.select_related("renter").filter(id=equipment_id).first()
    if not equipment or not equipment.is_active or equipment.renter.approval_status != "approved" or not equipment.renter.has_location:
        request.session["rental_search_error"] = tr["book_err_unavailable"]
        return redirect("farmer_rental_service")

    # Prevent equipment owners from booking their own machines
    if farmer.mobile == equipment.renter.mobile:
        request.session["rental_search_error"] = tr["book_err_self"]
        return redirect("farmer_rental_service")

    distance_km = geocoding_service.haversine_distance(
        farmer.latitude,
        farmer.longitude,
        equipment.renter.latitude,
        equipment.renter.longitude,
    )
    if distance_km is None:
        request.session["rental_search_error"] = tr["rent_search_err_loc"]
        return redirect("farmer_rental_service")

    distance_dec = pricing.money(Decimal(str(distance_km)))
    if distance_dec > equipment.renter.service_radius_km:
        request.session["rental_search_error"] = tr["book_err_out_of_radius"]
        return redirect("farmer_rental_service")

    booking = None
    with transaction.atomic():
        # Consistent lock ordering (Equipment -> RentalBooking) prevents race conditions on PostgreSQL
        equipment = Equipment.objects.select_for_update().select_related("renter").get(id=equipment.id)
        if not equipment.is_active or equipment.renter.approval_status != "approved" or not equipment.renter.has_location:
            request.session["rental_search_error"] = tr["book_err_unavailable"]
            return redirect("farmer_rental_service")

        if BlockedSlot.objects.filter(equipment=equipment, date=parsed_date, slot=slot).exists():
            request.session["rental_search_error"] = tr["book_err_blocked"]
            return redirect("farmer_rental_service")

        if RentalBooking.objects.filter(
            equipment=equipment,
            date=parsed_date,
            slot=slot,
            status__in=("accepted", "in_progress"),
        ).exists():
            request.session["rental_search_error"] = tr["book_err_slot_taken"]
            return redirect("farmer_rental_service")

        if RentalBooking.objects.filter(
            farmer=farmer,
            equipment=equipment,
            date=parsed_date,
            slot=slot,
            status__in=("requested", "accepted"),
        ).exists():
            request.session["rental_search_error"] = tr["book_err_duplicate"]
            return redirect("farmer_rental_service")

        # Server-side price calculation (never trusts browser-submitted values)
        quote = pricing.calculate_equipment_quote(
            equipment=equipment,
            acres=acres_val,
            one_way_distance_km=distance_dec,
        )
        serialized = pricing.serialize_quote(quote)

        booking = RentalBooking.objects.create(
            farmer=farmer,
            equipment=equipment,
            work_type=equipment.category,
            acres=acres_val,
            date=parsed_date,
            slot=slot,
            farm_location=farmer.general_location,
            farm_address=(farmer.address or ""),
            farm_latitude=farmer.latitude,
            farm_longitude=farmer.longitude,
            distance_km=distance_dec,
            quoted_total=quote["final_total"],
            price_breakdown=serialized,
            status="requested",
        )

    # Failure-safe SMS notification outside transaction
    notifications.notify_booking_requested(booking)
    request.session["farmer_booking_notice"] = tr["book_created_notice"]
    return redirect("farmer_rental_bookings")


def farmer_rental_bookings(request):
    """Farmer bookings dashboard showing only the authenticated farmer's own bookings."""
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    status_filter = request.GET.get("status", "all").strip().lower()
    qs = RentalBooking.objects.select_related("equipment", "equipment__renter", "review").filter(farmer=farmer)
    if status_filter in VALID_BOOKING_STATUSES:
        qs = qs.filter(status=status_filter)
    else:
        status_filter = "all"

    bookings = [_annotate_booking(b, tr) for b in qs]
    notice = request.session.pop("farmer_booking_notice", None)
    error = request.session.pop("farmer_booking_error", None)

    return render(
        request,
        "rentals/farmer_bookings.html",
        _base_context(
            request,
            active_language,
            tr,
            farmer=farmer,
            bookings=bookings,
            status_filter=status_filter,
            status_tabs=_status_tabs(tr),
            notice=notice,
            error=error,
        ),
    )


def farmer_cancel_booking(request, booking_id: int):
    """Allow a farmer to cancel their own Requested or Accepted booking (before work starts)."""
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("farmer_rental_bookings")

    booking = get_object_or_404(RentalBooking.objects.select_related("equipment", "equipment__renter"), id=booking_id)
    if booking.farmer_id != farmer.id:
        return HttpResponseForbidden(tr["book_err_permission"])

    with transaction.atomic():
        locked = RentalBooking.objects.select_for_update().select_related("equipment", "equipment__renter").get(id=booking.id)
        if not locked.can_farmer_cancel:
            request.session["farmer_booking_error"] = tr["book_err_invalid_transition"]
            return redirect("farmer_rental_bookings")

        locked.status = "cancelled"
        locked.save(update_fields=["status", "updated_at"])

    notifications.notify_booking_cancelled(locked)
    request.session["farmer_booking_notice"] = tr["book_cancelled_notice"]
    return redirect("farmer_rental_bookings")


def renter_bookings(request):
    """Owner bookings dashboard showing only bookings for the authenticated renter's equipment."""
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    status_filter = request.GET.get("status", "all").strip().lower()
    qs = RentalBooking.objects.select_related("equipment", "farmer", "review").filter(equipment__renter=renter)
    if status_filter in VALID_BOOKING_STATUSES:
        qs = qs.filter(status=status_filter)
    else:
        status_filter = "all"

    bookings = [_annotate_booking(b, tr) for b in qs]
    notice = request.session.pop("renter_booking_notice", None)
    error = request.session.pop("renter_booking_error", None)

    return render(
        request,
        "rentals/owner_bookings.html",
        _base_context(
            request,
            active_language,
            tr,
            renter=renter,
            bookings=bookings,
            status_filter=status_filter,
            status_tabs=_status_tabs(tr),
            notice=notice,
            error=error,
        ),
    )


def renter_update_booking_status(request, booking_id: int, new_status: str):
    """
    Owner booking status transition handler with strict server-side validation:
    - requested -> accepted (atomic, recalculates quote, auto-declines competing pending requests, catches IntegrityError)
    - requested -> declined
    - accepted -> in_progress
    - in_progress -> completed
    """
    renter, err = _get_authenticated_renter(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    if request.method != "POST":
        return redirect("renter_bookings")


    booking = get_object_or_404(
        RentalBooking.objects.select_related("equipment", "equipment__renter", "farmer"),
        id=booking_id,
    )
    if booking.equipment.renter_id != renter.id:
        return HttpResponseForbidden(tr["book_err_permission"])

    target = (new_status or "").strip().lower()
    if target not in VALID_BOOKING_STATUSES:
        request.session["renter_booking_error"] = tr["book_err_invalid_transition"]
        return redirect("renter_bookings")


    auto_declined: list[RentalBooking] = []
    accepted_booking = None
    declined_booking = None

    if target == "accepted":
        try:
            with transaction.atomic():
                # Consistent lock ordering: lock parent Equipment first to serialize slot checks & concurrent acceptances
                locked_equipment = Equipment.objects.select_for_update().select_related("renter").get(id=booking.equipment_id)
                locked = (
                    RentalBooking.objects
                    .select_for_update()
                    .select_related("equipment", "equipment__renter", "farmer")
                    .get(id=booking.id)
                )
                if not locked.can_owner_transition_to("accepted"):
                    request.session["renter_booking_error"] = tr["book_err_invalid_transition"]
                    return redirect("renter_bookings")


                if BlockedSlot.objects.filter(
                    equipment=locked_equipment,
                    date=locked.date,
                    slot=locked.slot,
                ).exists():
                    request.session["renter_booking_error"] = tr["book_err_blocked"]
                    return redirect("renter_bookings")


                # Re-verify no competing accepted/in-progress booking exists
                if RentalBooking.objects.filter(
                    equipment=locked.equipment,
                    date=locked.date,
                    slot=locked.slot,
                    status__in=("accepted", "in_progress"),
                ).exclude(id=locked.id).exists():
                    request.session["renter_booking_error"] = tr["book_err_conflict"]
                    return redirect("renter_bookings")


                # Recalculate quote server-side right before acceptance and freeze snapshot
                fresh_quote = pricing.calculate_equipment_quote(
                    equipment=locked.equipment,
                    acres=locked.acres,
                    one_way_distance_km=locked.distance_km,
                )
                locked.quoted_total = fresh_quote["final_total"]
                locked.price_breakdown = pricing.serialize_quote(fresh_quote)
                locked.status = "accepted"
                locked.save(update_fields=["quoted_total", "price_breakdown", "status", "updated_at"])
                accepted_booking = locked

                # Automatically decline all other competing pending requests for same equipment/date/slot
                competing_qs = (
                    RentalBooking.objects
                    .select_related("equipment", "equipment__renter", "farmer")
                    .filter(
                        equipment=locked.equipment,
                        date=locked.date,
                        slot=locked.slot,
                        status="requested",
                    )
                    .exclude(id=locked.id)
                )
                auto_declined = list(competing_qs)
                if auto_declined:
                    competing_ids = [c.id for c in auto_declined]
                    RentalBooking.objects.filter(id__in=competing_ids).update(status="declined")
        except IntegrityError:
            request.session["renter_booking_error"] = tr["book_err_conflict"]
            return redirect("renter_bookings")


        notifications.notify_booking_accepted(accepted_booking)
        for comp in auto_declined:
            comp.status = "declined"
            notifications.notify_booking_declined(comp)

        request.session["renter_booking_notice"] = tr["book_accepted_notice"]
        return redirect("renter_bookings")


    # Non-acceptance transitions (declined, in_progress, completed)
    with transaction.atomic():
        locked = (
            RentalBooking.objects
            .select_for_update()
            .select_related("equipment", "equipment__renter", "farmer")
            .get(id=booking.id)
        )
        if not locked.can_owner_transition_to(target):
            request.session["renter_booking_error"] = tr["book_err_invalid_transition"]
            return redirect("renter_bookings")


        locked.status = target
        locked.save(update_fields=["status", "updated_at"])
        if target == "declined":
            declined_booking = locked

    if declined_booking is not None:
        notifications.notify_booking_declined(declined_booking)
        request.session["renter_booking_notice"] = tr["book_declined_notice"]
    elif target == "in_progress":
        request.session["renter_booking_notice"] = tr["book_started_notice"]
    elif target == "completed":
        request.session["renter_booking_notice"] = tr["book_completed_notice"]

    return redirect("renter_bookings")


# ---------------------------------------------------------------------------
# Phase 5: Equipment Reviews (One immutable review per completed booking)
# ---------------------------------------------------------------------------

def farmer_submit_review(request, booking_id: int):
    """
    Allow only the farmer associated with a COMPLETED booking to submit
    one immutable review (rating 1-5 + optional written feedback).
    """
    farmer, err = _get_authenticated_farmer(request)
    if err:
        return err

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    booking = get_object_or_404(
        RentalBooking.objects.select_related("equipment", "equipment__renter"),
        id=booking_id,
    )
    if booking.farmer_id != farmer.id:
        return HttpResponseForbidden(tr["rev_err_permission"])

    if booking.status != "completed":
        request.session["farmer_booking_error"] = tr["rev_err_not_completed"]
        return redirect("farmer_rental_bookings")

    if EquipmentReview.objects.filter(booking=booking).exists():
        request.session["farmer_booking_error"] = tr["rev_err_duplicate"]
        return redirect("farmer_rental_bookings")

    error = None
    form_rating = ""
    form_feedback = ""

    if request.method == "POST":
        form_rating = request.POST.get("rating", "").strip()
        form_feedback = request.POST.get("feedback", "").strip()

        if not form_rating.isdigit() or not (1 <= int(form_rating) <= 5):
            error = tr["rev_err_rating"]
        elif len(form_feedback) > 1000:
            error = tr["rev_err_feedback_len"]
        else:
            try:
                with transaction.atomic():
                    EquipmentReview.objects.create(
                        booking=booking,
                        farmer=farmer,
                        equipment=booking.equipment,
                        rating=int(form_rating),
                        feedback=form_feedback,
                    )
                request.session["farmer_booking_notice"] = tr["rev_saved_notice"]
                return redirect("farmer_rental_bookings")
            except IntegrityError:
                request.session["farmer_booking_error"] = tr["rev_err_duplicate"]
                return redirect("farmer_rental_bookings")

    return render(
        request,
        "rentals/submit_review.html",
        _base_context(
            request,
            active_language,
            tr,
            farmer=farmer,
            booking=booking,
            form_rating=form_rating,
            form_feedback=form_feedback,
            error=error,
        ),
        status=400 if error else 200,
    )

