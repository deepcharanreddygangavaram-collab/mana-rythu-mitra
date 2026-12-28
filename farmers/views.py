from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, Http404, HttpResponseForbidden, JsonResponse
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q, Max
from django.contrib import messages
from .models import (
    Farmer, Scheme, FarmerCrop, CropDiseaseReport,
    Buyer, CropListing, BuyerOffer,
    BuyerCropRequirement, FarmerSupplyResponse
)
from .services import gemini_service, sms_service, geocoding_service
from .translations import (
    SUPPORTED_LANGUAGES,
    SUPPORTED_LANGUAGE_NAMES,
    VALID_ROLES,
    get_all_translations,
    get_language_native,
    get_translations,
    normalize_language,
    translate,
)
from decimal import Decimal, InvalidOperation
from datetime import datetime, date
import logging
import random
import os
import time

logger = logging.getLogger(__name__)


def _get_session_language(request):
    """Resolve active language from query param or session, defaulting to English."""
    lang_param = request.GET.get("lang", "").strip()
    if lang_param in SUPPORTED_LANGUAGE_NAMES:
        request.session["active_language"] = lang_param
        request.session["selected_languages"] = [lang_param]
        request.session["selected_languages_str"] = lang_param
        return lang_param
    saved = request.session.get("active_language")
    if saved in SUPPORTED_LANGUAGE_NAMES:
        return saved
    selected_list = request.session.get("selected_languages") or []
    for item in selected_list:
        if item in SUPPORTED_LANGUAGE_NAMES:
            return item
    return "English"


def _get_authenticated_farmer_for_role(request):
    """
    Validate that the current session has an authenticated Farmer AND does not
    belong to a conflicting non-farmer role.
    Returns (farmer, redirect_response_or_None).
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


def select_language(request):
    """
    PAGE 1: Language selection step.
    - Initially NO language is selected automatically.
    - Users pick a single preferred language individually.
    - Selecting a language immediately updates the page and Continue button.
    - Persists the selected language in the Django session.
    """
    if request.method == "POST":
        chosen_language = request.POST.get("language", "").strip()
        if not chosen_language:
            # Backward compatibility if a legacy form posts 'languages'
            posted_list = [l.strip() for l in request.POST.getlist("languages") if l.strip()]
            chosen_language = posted_list[0] if posted_list else ""

        if not chosen_language or chosen_language not in SUPPORTED_LANGUAGE_NAMES:
            return render(request, "farmers/select_language.html", {
                "languages": SUPPORTED_LANGUAGES,
                "selected_language": "",
                "active_language": "",
                "tr": get_translations("English"),
                "all_translations": get_all_translations(),
                "error": translate("English", "error_select_language"),
            })

        request.session["selected_languages"] = [chosen_language]
        request.session["selected_languages_str"] = chosen_language
        request.session["active_language"] = chosen_language

        return redirect("select_role")

    # On GET: preserve selection only if user already picked a single language in this session
    # (so clicking Back from Role Selection keeps it); otherwise start with NONE selected.
    saved_lang = request.session.get("active_language", "")
    selected_language = saved_lang if saved_lang in SUPPORTED_LANGUAGE_NAMES else ""
    display_lang = selected_language or "English"

    return render(request, "farmers/select_language.html", {
        "languages": SUPPORTED_LANGUAGES,
        "selected_language": selected_language,
        "active_language": selected_language,
        "active_language_native": get_language_native(selected_language) if selected_language else "",
        "tr": get_translations(display_lang),
        "all_translations": get_all_translations(),
    })


def select_role(request):
    """
    PAGE 2: User role selection step (Farmer, Trader, Renter).
    Validates role strictly on the backend and persists in session.
    """
    saved_lang = request.session.get("active_language")
    if not saved_lang or saved_lang not in SUPPORTED_LANGUAGE_NAMES:
        return redirect("select_language")

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    error = None

    if request.method == "POST":
        role = request.POST.get("role", "").strip().lower()
        if role not in VALID_ROLES:
            error = tr["error_select_role"]
        else:
            request.session["selected_role"] = role
            return redirect("auth_options")

    current_role = request.session.get("selected_role", "")
    if current_role not in VALID_ROLES:
        current_role = ""

    roles = [
        {"key": "farmer", "icon": "👨‍🌾", "title": tr["role_farmer_title"], "desc": tr["role_farmer_desc"]},
        {"key": "trader", "icon": "🏢", "title": tr["role_trader_title"], "desc": tr["role_trader_desc"]},
        {"key": "renter", "icon": "🚜", "title": tr["role_renter_title"], "desc": tr["role_renter_desc"]},
    ]

    return render(request, "farmers/select_role.html", {
        "roles": roles,
        "selected_role": current_role,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "error": error,
    })


def api_reverse_geocode(request):
    """
    AJAX endpoint for Leaflet map reverse geocoding.
    Accepts GET params ?lat=...&lon=...
    Returns JSON with parsed state, district, village, pincode, address.
    """
    lat = request.GET.get("lat")
    lon = request.GET.get("lon")
    result = geocoding_service.reverse_geocode(lat, lon)
    return JsonResponse(result)


def api_search_location(request):
    """
    AJAX endpoint for location/place search autocomplete on the map.
    Accepts GET param ?q=...
    Returns JSON list of matching locations.
    """
    q = request.GET.get("q", "").strip()
    result = geocoding_service.search_places(q)
    return JsonResponse(result)


def auth_options(request):
    """
    PAGE 3: Role-aware Registration and Login page.
    Displays two vertically arranged buttons in exact order:
    1. Registration
    2. Login
    """
    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    selected_role = request.session.get("selected_role", "")
    if selected_role not in VALID_ROLES:
        return redirect("select_role")

    from django.urls import reverse

    if selected_role == "farmer":
        role_icon = "👨‍🌾"
        role_title = tr["role_farmer_title"]
        register_url = reverse("register_farmer")
        login_url = reverse("login_farmer")
        register_desc = tr["auth_desc_farmer_register"]
        login_desc = tr["auth_desc_farmer_login"]
    elif selected_role == "trader":
        role_icon = "🏢"
        role_title = tr["role_trader_title"]
        register_url = reverse("buyer_register")
        login_url = reverse("buyer_login")
        register_desc = tr["auth_desc_trader_register"]
        login_desc = tr["auth_desc_trader_login"]
    else:  # renter
        role_icon = "🚜"
        role_title = tr["role_renter_title"]
        register_url = reverse("renter_register")
        login_url = reverse("renter_login")
        register_desc = tr["auth_desc_renter_register"]
        login_desc = tr["auth_desc_renter_login"]

    return render(request, "farmers/auth_options.html", {
        "selected_languages": request.session.get("selected_languages", [active_language]),
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "selected_role": selected_role,
        "role_icon": role_icon,
        "role_title": role_title,
        "register_url": register_url,
        "login_url": login_url,
        "register_desc": register_desc,
        "login_desc": login_desc,
        "tr": tr,
        "is_logged_in": bool(request.session.get("farmer_id")) if selected_role == "farmer" else bool(request.session.get("buyer_id")) if selected_role == "trader" else False,
        "farmer_name": request.session.get("farmer_name"),
        "buyer_business_name": request.session.get("buyer_business_name"),
    })


def login_farmer(request):
    """
    Farmer login page via mobile number.
    Sends a 6-digit OTP to existing registered farmers.
    """
    if request.session.get("selected_role") in ("trader", "renter"):
        return redirect("auth_options")

    active_language = _get_session_language(request)
    selected_languages = request.session.get("selected_languages", [active_language])
    tr = get_translations(active_language)

    mobile_param = request.GET.get("mobile", "").strip()

    if request.method == "POST":
        mobile = request.POST.get("mobile", "").strip()
        posted_lang = request.POST.get("active_language", active_language).strip()
        current_active = normalize_language(posted_lang, default=active_language)
        request.session["active_language"] = current_active
        request.session["selected_role"] = "farmer"
        tr = get_translations(current_active)

        if not (len(mobile) == 10 and mobile.isdigit()):
            return render(request, "farmers/login.html", {
                "selected_languages": selected_languages,
                "active_language": current_active,
                "active_language_native": get_language_native(current_active),
                "tr": tr,
                "error": tr["login_err_mobile"],
                "entered_mobile": mobile,
            })

        farmer = Farmer.objects.filter(mobile=mobile).first()
        if not farmer:
            return render(request, "farmers/login.html", {
                "selected_languages": selected_languages,
                "active_language": current_active,
                "active_language_native": get_language_native(current_active),
                "tr": tr,
                "error": tr["login_err_not_reg"],
                "not_registered": True,
                "entered_mobile": mobile,
            })

        # Generate 6-digit OTP
        otp = str(random.randint(100000, 999999))
        request.session["otp"] = otp
        request.session["otp_mobile"] = mobile
        request.session["otp_farmer_name"] = farmer.name
        request.session["otp_farmer_id"] = farmer.id
        request.session["otp_action"] = "login"
        request.session["otp_attempts"] = 0

        print(f"\n==========================================")
        print(f"🌾 Rythu Mitra LOGIN OTP for {mobile} ({farmer.name}): {otp}")
        print(f"==========================================\n")

        return redirect("verify_otp")

    return render(request, "farmers/login.html", {
        "selected_languages": selected_languages,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "entered_mobile": mobile_param,
    })


def register_farmer(request):
    """
    Farmer registration page. Reuses OTP verification and Farmer model.
    Supports manual entry or permission-based geolocation auto-fill for
    village, district, town, state, and PIN code.
    """
    if request.session.get("selected_role") in ("trader", "renter"):
        return redirect("auth_options")

    active_language = _get_session_language(request)
    selected_languages = request.session.get("selected_languages", [active_language])
    tr = get_translations(active_language)

    prefill_mobile = request.GET.get("mobile", "").strip()

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        mobile = request.POST.get("mobile", "").strip()
        state = request.POST.get("state", "").strip() or "Andhra Pradesh"
        district = request.POST.get("district", "").strip()
        town = request.POST.get("town", "").strip()
        village = request.POST.get("village", "").strip()
        total_land_raw = request.POST.get("total_land_acres", "").strip()
        address = request.POST.get("address", "").strip()
        pincode = request.POST.get("pincode", "").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()
        posted_lang = request.POST.get("active_language", active_language).strip()
        current_active = normalize_language(posted_lang, default=active_language)
        request.session["active_language"] = current_active
        request.session["selected_role"] = "farmer"
        tr = get_translations(current_active)

        form_ctx = {
            "selected_languages": selected_languages,
            "active_language": current_active,
            "active_language_native": get_language_native(current_active),
            "tr": tr,
            "form_name": name,
            "form_mobile": mobile,
            "form_state": state,
            "form_district": district,
            "form_town": town,
            "form_village": village,
            "form_total_land_acres": total_land_raw,
            "form_address": address,
            "form_pincode": pincode,
            "form_latitude": lat_str,
            "form_longitude": lon_str,
        }

        if not (
            name and len(mobile) == 10 and mobile.isdigit()
            and state and district and village
        ):
            form_ctx["error"] = tr["reg_err_required"]
            return render(request, "farmers/register.html", form_ctx)

        # Validate total agricultural land in acres if supplied
        total_land_val = None
        if total_land_raw:
            try:
                total_land_val = Decimal(total_land_raw)
                if total_land_val <= 0 or total_land_val > Decimal("99999.99"):
                    form_ctx["error"] = tr["reg_err_land"]
                    return render(request, "farmers/register.html", form_ctx)
            except (InvalidOperation, ValueError):
                form_ctx["error"] = tr["reg_err_land"]
                return render(request, "farmers/register.html", form_ctx)

        # Validate coordinates if provided
        lat_val = None
        lon_val = None
        if lat_str and lon_str:
            is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
            if is_valid:
                lat_val = Decimal(str(f_lat))
                lon_val = Decimal(str(f_lon))
            else:
                form_ctx["error"] = tr["reg_err_coords"]
                return render(request, "farmers/register.html", form_ctx)

        if Farmer.objects.filter(mobile=mobile).exists():
            form_ctx["error"] = tr["reg_err_exists"]
            form_ctx["already_registered"] = True
            return render(request, "farmers/register.html", form_ctx)

        otp = str(random.randint(100000, 999999))

        request.session["pending_farmer"] = {
            "name": name,
            "mobile": mobile,
            "state": state,
            "district": district,
            "town": town,
            "village": village,
            "total_land_acres": str(total_land_val) if total_land_val is not None else None,
            "address": address or None,
            "pincode": pincode or None,
            "latitude": str(lat_val) if lat_val is not None else None,
            "longitude": str(lon_val) if lon_val is not None else None,
            "languages": ", ".join(selected_languages),
        }
        request.session["otp"] = otp
        request.session["otp_mobile"] = mobile
        request.session["otp_farmer_name"] = name
        request.session["otp_action"] = "register"
        request.session["otp_attempts"] = 0

        print(f"\n==========================================")
        print(f"🌾 Rythu Mitra REGISTRATION OTP for {mobile} ({name}): {otp}")
        print(f"==========================================\n")

        return redirect("verify_otp")

    return render(request, "farmers/register.html", {
        "selected_languages": selected_languages,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "form_mobile": prefill_mobile,
    })


def verify_otp(request):
    """
    Unified OTP verification view for both Registration and Login flows.
    Redirects authenticated farmers to the Farmer Dashboard.
    """
    saved_otp = request.session.get("otp")
    otp_mobile = request.session.get("otp_mobile")
    otp_action = request.session.get("otp_action", "login")  # 'login' or 'register'
    otp_farmer_name = request.session.get("otp_farmer_name", "")
    active_language = _get_session_language(request)
    selected_languages = request.session.get("selected_languages", [active_language])
    tr = get_translations(active_language)

    # If no OTP in session, redirect to auth options
    if not saved_otp or not otp_mobile:
        return redirect("auth_options")

    masked_mobile = f"+91 ******{otp_mobile[-4:]}" if len(otp_mobile) == 10 else otp_mobile

    if request.method == "POST":
        entered_otp = request.POST.get("otp", "").strip()
        attempts = request.session.get("otp_attempts", 0)

        if attempts >= 5:
            request.session.pop("otp", None)
            request.session.pop("otp_mobile", None)
            request.session.pop("otp_action", None)
            request.session.pop("otp_farmer_name", None)
            request.session.pop("pending_farmer", None)
            request.session.pop("otp_attempts", None)
            target_view = "login_farmer" if otp_action == "login" else "register_farmer"
            return redirect(target_view)

        request.session["otp_attempts"] = attempts + 1

        if entered_otp == saved_otp:
            if otp_action == "register":
                pending_farmer = request.session.get("pending_farmer")
                if pending_farmer:
                    create_data = dict(pending_farmer)
                    if create_data.get("latitude"):
                        create_data["latitude"] = Decimal(str(create_data["latitude"]))
                    if create_data.get("longitude"):
                        create_data["longitude"] = Decimal(str(create_data["longitude"]))
                    if create_data.get("total_land_acres"):
                        create_data["total_land_acres"] = Decimal(str(create_data["total_land_acres"]))
                    farmer = Farmer.objects.create(**create_data)
                    request.session["selected_role"] = "farmer"
                    request.session["farmer_id"] = farmer.id
                    request.session["farmer_name"] = farmer.name
                    request.session["farmer_mobile"] = farmer.mobile
                    request.session["farmer_state"] = farmer.state
                    request.session["farmer_district"] = farmer.district
                    request.session["farmer_town"] = farmer.town
                    request.session["farmer_village"] = farmer.village
                    request.session["farmer_latitude"] = str(farmer.latitude) if farmer.latitude else None
                    request.session["farmer_longitude"] = str(farmer.longitude) if farmer.longitude else None

                request.session.pop("otp", None)
                request.session.pop("otp_mobile", None)
                request.session.pop("otp_action", None)
                request.session.pop("otp_farmer_name", None)
                request.session.pop("pending_farmer", None)
                request.session.pop("otp_attempts", None)

                return redirect("farmer_dashboard")

            else:  # Login flow
                farmer_id = request.session.get("otp_farmer_id")
                farmer = (
                    Farmer.objects.filter(id=farmer_id).first()
                    if farmer_id
                    else Farmer.objects.filter(mobile=otp_mobile).first()
                )
                if farmer:
                    request.session["selected_role"] = "farmer"
                    request.session["farmer_id"] = farmer.id
                    request.session["farmer_name"] = farmer.name
                    request.session["farmer_mobile"] = farmer.mobile
                    request.session["farmer_state"] = farmer.state
                    request.session["farmer_district"] = farmer.district
                    request.session["farmer_town"] = farmer.town
                    request.session["farmer_village"] = farmer.village
                    request.session["farmer_latitude"] = str(farmer.latitude) if farmer.latitude else None
                    request.session["farmer_longitude"] = str(farmer.longitude) if farmer.longitude else None

                request.session.pop("otp", None)
                request.session.pop("otp_mobile", None)
                request.session.pop("otp_action", None)
                request.session.pop("otp_farmer_name", None)
                request.session.pop("otp_farmer_id", None)
                request.session.pop("otp_attempts", None)

                return redirect("farmer_dashboard")

        return render(request, "farmers/verify_otp.html", {
            "error": tr["otp_err_invalid"],
            "otp_action": otp_action,
            "masked_mobile": masked_mobile,
            "mobile": otp_mobile,
            "farmer_name": otp_farmer_name,
            "demo_otp": saved_otp,
            "active_language": active_language,
            "active_language_native": get_language_native(active_language),
            "selected_languages": selected_languages,
            "tr": tr,
        })

    return render(request, "farmers/verify_otp.html", {
        "otp_action": otp_action,
        "masked_mobile": masked_mobile,
        "mobile": otp_mobile,
        "farmer_name": otp_farmer_name,
        "demo_otp": saved_otp,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "selected_languages": selected_languages,
        "tr": tr,
    })


def resend_otp(request):
    """
    Resends a new 6-digit OTP for the active mobile number in session.
    """
    otp_mobile = request.session.get("otp_mobile")
    if not otp_mobile:
        return redirect("auth_options")

    new_otp = str(random.randint(100000, 999999))
    request.session["otp"] = new_otp
    request.session["otp_attempts"] = 0
    otp_farmer_name = request.session.get("otp_farmer_name", "")

    print(f"\n==========================================")
    print(f"🌾 Rythu Mitra RESENT OTP for {otp_mobile} ({otp_farmer_name}): {new_otp}")
    print(f"==========================================\n")

    return redirect("verify_otp")


def logout_farmer(request):
    """
    Logs out the authenticated farmer while preserving preferred language.
    """
    request.session.pop("farmer_id", None)
    request.session.pop("farmer_name", None)
    request.session.pop("farmer_mobile", None)
    request.session.pop("farmer_state", None)
    request.session.pop("farmer_district", None)
    request.session.pop("farmer_town", None)
    request.session.pop("farmer_village", None)
    request.session.pop("farmer_latitude", None)
    request.session.pop("farmer_longitude", None)
    if request.session.get("selected_role") not in VALID_ROLES:
        request.session["selected_role"] = "farmer"
    return redirect("auth_options")


def farmer_dashboard(request):
    """
    PAGE 4: Farmer Dashboard.
    Requires authenticated farmer account and farmer role.
    Shows five vertical service buttons in exact order:
      1. Register Crop Details
      2. Check Crop Health
      3. Check Weather Alerts
      4. Sell Your Crops
      5. Rental Service
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    request.session["selected_role"] = "farmer"
    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    return render(request, "farmers/farmer_dashboard.html", {
        "farmer": farmer,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "is_logged_in": True,
        "farmer_name": farmer.name,
    })


def farmer_weather_alerts(request):
    """
    Placeholder page for Weather Alerts (no weather integration exists yet).
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    return render(request, "farmers/service_placeholder.html", {
        "farmer": farmer,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "icon": "🌦️",
        "page_title": tr["weather_title"],
        "heading": tr["weather_coming_title"],
        "description": tr["weather_coming_desc"],
        "location_label": tr["weather_location_label"],
        "location_value": farmer.general_location,
        "back_url_name": "farmer_dashboard",
        "back_label": tr["weather_back_dash"],
    })


def farmer_rental_service(request):
    """
    Placeholder page for Rental Service button on the Farmer Dashboard.
    No rental models, forms, booking systems, or payments are implemented yet.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    active_language = _get_session_language(request)
    tr = get_translations(active_language)

    return render(request, "farmers/service_placeholder.html", {
        "farmer": farmer,
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "icon": "🚜",
        "page_title": tr["rental_title"],
        "heading": tr["rental_coming_title"],
        "description": tr["rental_coming_desc"],
        "back_url_name": "farmer_dashboard",
        "back_label": tr["rental_back_dash"],
    })


def renter_auth_placeholder(request, mode="register"):
    """
    Placeholder navigation page for Renter Registration / Login.
    Keeps the architecture ready for future renter features without fake auth or DB models.
    """
    if request.session.get("selected_role") != "renter":
        return redirect("select_role")

    active_language = _get_session_language(request)
    tr = get_translations(active_language)
    is_login = (mode == "login")

    return render(request, "farmers/service_placeholder.html", {
        "active_language": active_language,
        "active_language_native": get_language_native(active_language),
        "tr": tr,
        "icon": "🚜",
        "page_title": tr["renter_login_title"] if is_login else tr["renter_reg_title"],
        "heading": tr["renter_login_title"] if is_login else tr["renter_reg_title"],
        "description": tr["renter_coming_desc"],
        "back_url_name": "auth_options",
        "back_label": tr["renter_back_auth"],
        "secondary_url_name": "select_role",
        "secondary_label": tr["renter_back_role"],
    })


def registration_success(request):
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")
    schemes = Scheme.objects.filter(is_active=True)
    return render(request, "farmers/success.html", {
        "selected_languages": selected_languages,
        "active_language": active_language,
        "schemes": schemes,
        "is_logged_in": bool(request.session.get("farmer_id")),
        "farmer_name": request.session.get("farmer_name"),
    })


def farmer_profile(request):
    """
    Farmer profile & location completion/update view.
    Allows farmers to view and pin/update their home/farm location on an interactive map.
    """
    farmer_id = request.session.get("farmer_id")
    if not farmer_id:
        return redirect("login_farmer")

    farmer = Farmer.objects.filter(id=farmer_id).first()
    if not farmer:
        return redirect("login_farmer")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")
    success_message = None
    error_message = None

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        state = request.POST.get("state", "").strip()
        district = request.POST.get("district", "").strip()
        village = request.POST.get("village", "").strip()
        address = request.POST.get("address", "").strip()
        pincode = request.POST.get("pincode", "").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()

        if name:
            farmer.name = name
        if state:
            farmer.state = state
        if district:
            farmer.district = district
        if village:
            farmer.village = village
        farmer.address = address or None
        farmer.pincode = pincode or None

        if lat_str and lon_str:
            is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
            if is_valid:
                farmer.latitude = Decimal(str(f_lat))
                farmer.longitude = Decimal(str(f_lon))
            else:
                error_message = "చెల్లని అక్షాంశం లేదా రేఖాంశం. దయచేసి మ్యాప్‌లో లొకేషన్‌ను మళ్లీ పిన్ చేయండి / Invalid coordinates. Please pin location on map again."

        if not error_message:
            farmer.save()
            request.session["farmer_name"] = farmer.name
            request.session["farmer_state"] = farmer.state
            request.session["farmer_district"] = farmer.district
            request.session["farmer_village"] = farmer.village
            request.session["farmer_latitude"] = str(farmer.latitude) if farmer.latitude else None
            request.session["farmer_longitude"] = str(farmer.longitude) if farmer.longitude else None
            success_message = "మీ లొకేషన్ మరియు ప్రొఫైల్ వివరాలు విజయవంతంగా భద్రపరచబడ్డాయి! / Profile and location saved successfully!"

    return render(request, "farmers/farmer_profile.html", {
        "farmer": farmer,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "success_message": success_message,
        "error_message": error_message,
        "is_logged_in": True,
        "farmer_name": farmer.name,
        "farmer_mobile": farmer.mobile,
    })


def schemes_list(request):
    """
    Displays active agricultural schemes configured in the backend,
    translated into the farmer's selected language.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.GET.get("lang") or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")

    if active_language:
        request.session["active_language"] = active_language

    schemes = Scheme.objects.filter(is_active=True)

    return render(request, "farmers/schemes.html", {
        "schemes": schemes,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": bool(request.session.get("farmer_id")),
        "farmer_name": request.session.get("farmer_name"),
        "farmer_mobile": request.session.get("farmer_mobile"),
        "farmer_village": request.session.get("farmer_village"),
        "farmer_district": request.session.get("farmer_district"),
        "farmer_state": request.session.get("farmer_state"),
    })


def add_farmer_crop(request):
    """
    Allows authenticated farmers to enter the crop they are currently growing.
    Redirects to login if the farmer is not authenticated in session.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.GET.get("lang") or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")
    if active_language:
        request.session["active_language"] = active_language

    error = None
    form_data = {
        "crop_name": "",
        "land_area": "",
        "area_unit": "Acres",
        "sowing_date": "",
    }

    if request.method == "POST":
        crop_name = request.POST.get("crop_name", "").strip()
        land_area_raw = request.POST.get("land_area", "").strip()
        area_unit = request.POST.get("area_unit", "Acres").strip()
        sowing_date_raw = request.POST.get("sowing_date", "").strip()

        form_data = {
            "crop_name": crop_name,
            "land_area": land_area_raw,
            "area_unit": area_unit,
            "sowing_date": sowing_date_raw,
        }

        # Validation
        if not crop_name:
            error = "దయచేసి పంట పేరు నమోదు చేయండి / Please enter the crop name."

        land_area = None
        if not error and land_area_raw:
            try:
                land_area = Decimal(land_area_raw)
                if land_area <= 0:
                    error = "భూమి విస్తీర్ణం 0 కంటే ఎక్కువగా ఉండాలి / Land area must be greater than 0."
                elif land_area > Decimal("99999.99"):
                    error = "భూమి విస్తీర్ణం సరైన పరిమితిలో ఉండాలి / Land area must be less than 100,000."
            except (InvalidOperation, ValueError):
                error = "దయచేసి సరైన సంఖ్యలో భూమి విస్తీర్ణం నమోదు చేయండి / Please enter a valid decimal number for land area."

        if area_unit not in ["Acres", "Hectares"]:
            area_unit = "Acres"

        sowing_date = None
        if not error and sowing_date_raw:
            try:
                sowing_date = datetime.strptime(sowing_date_raw, "%Y-%m-%d").date()
            except ValueError:
                error = "దయచేసి సరైన తేదీని ఎంచుకోండి / Please enter a valid date (YYYY-MM-DD)."

        if not error:
            FarmerCrop.objects.create(
                farmer=farmer,
                crop_name=crop_name,
                land_area=land_area,
                area_unit=area_unit,
                sowing_date=sowing_date,
            )
            return redirect("farmer_crops_list")

    today_str = date.today().strftime("%Y-%m-%d")

    return render(request, "farmers/add_crop.html", {
        "farmer": farmer,
        "error": error,
        "form_data": form_data,
        "today_str": today_str,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": True,
        "farmer_name": farmer.name,
    })


def farmer_crops_list(request):
    """
    Displays the list of registered crops for the currently authenticated farmer.
    Redirects to login if the farmer is not authenticated in session.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.GET.get("lang") or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")
    if active_language:
        request.session["active_language"] = active_language

    crops = FarmerCrop.objects.filter(farmer=farmer).order_by("-created_date")

    return render(request, "farmers/crops_list.html", {
        "farmer": farmer,
        "crops": crops,
        "crops_count": crops.count(),
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": True,
        "farmer_name": farmer.name,
        "farmer_mobile": farmer.mobile,
        "farmer_village": farmer.village,
        "farmer_district": farmer.district,
    })


def crop_disease_detection(request):
    """
    Crop Disease Detection view.
    Provides camera capture, file upload, crop selector, language selector, and image preview.
    Saves report and analyzes uploaded image bytes via Google Gemini API.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    supported_language_names = {lang["name"] for lang in SUPPORTED_LANGUAGES}
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = (
        request.GET.get("lang")
        or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")
    )
    if active_language not in supported_language_names:
        active_language = "Telugu"
    request.session["active_language"] = active_language

    farmer_crops = farmer.crops.all().order_by("-created_date")
    error = None

    if request.method == "POST":
        image_file = request.FILES.get("image") or request.FILES.get("image_camera")
        crop_id = request.POST.get("crop_id", "").strip()
        posted_language = request.POST.get("language", "").strip()
        if posted_language in supported_language_names:
            active_language = posted_language
            request.session["active_language"] = active_language

        resolved_mime = None
        # Validate image file presence, format, and size
        if not image_file:
            error = "దయచేసి విశ్లేషణ కోసం పంట ఆకు లేదా మొక్క ఫోటోను ఎంచుకోండి లేదా తీయండి / Please take a photo or upload an image to analyze."
        else:
            filename = (image_file.name or "").lower()
            allowed_extensions = (".jpg", ".jpeg", ".png", ".webp")
            content_type = getattr(image_file, "content_type", None)
            normalized_ct = gemini_service.normalize_mime_type(content_type)
            has_valid_ext = any(filename.endswith(ext) for ext in allowed_extensions)

            if not has_valid_ext:
                error = "దయచేసి సరైన ఫోటో ఫైల్ (JPG, JPEG, PNG, WEBP) మాత్రమే ఎంచుకోండి / Please upload a valid image file (JPG, JPEG, PNG, WEBP)."
            elif content_type and content_type.lower() not in ("application/octet-stream", "") and not normalized_ct:
                error = "దయచేసి సరైన ఫోటో ఫైల్ (JPG, JPEG, PNG, WEBP) మాత్రమే ఎంచుకోండి / Please upload a valid image file (JPG, JPEG, PNG, WEBP)."
            elif image_file.size > 5 * 1024 * 1024:
                error = "ఫోటో సైజు 5MB కంటే తక్కువగా ఉండాలి / Image file size must be less than 5 MB."
            else:
                resolved_mime = gemini_service.resolve_mime_type(filename=filename, content_type=content_type)
                if not resolved_mime:
                    error = "దయచేసి సరైన ఫోటో ఫైల్ (JPG, JPEG, PNG, WEBP) మాత్రమే ఎంచుకోండి / Please upload a valid image file (JPG, JPEG, PNG, WEBP)."

        if not error:
            selected_crop = None
            if crop_id:
                selected_crop = FarmerCrop.objects.filter(id=crop_id, farmer=farmer).first()

            # Save initial report record in the existing CropDiseaseReport model
            report = CropDiseaseReport.objects.create(
                farmer=farmer,
                crop=selected_crop,
                image=image_file,
                status="Pending",
                predicted_disease=None,
                confidence_score=None,
                explanation="Analysis is in progress.",
            )

            # Read image bytes via Django's FileField interface (storage-backend safe)
            crop_name = selected_crop.crop_name if selected_crop else None
            try:
                with report.image.open("rb") as stored_image:
                    image_bytes = stored_image.read()

                analysis_result = gemini_service.analyze_crop_image(
                    image_bytes=image_bytes,
                    mime_type=resolved_mime,
                    crop_name=crop_name,
                    language=active_language,
                )
                report.status = analysis_result.get("status", "Failed")
                report.predicted_disease = analysis_result.get("predicted_disease")
                report.confidence_score = None  # Never store fabricated confidence percentages
                report.explanation = analysis_result.get("explanation") or ""
                report.save()
            except Exception:
                logger.exception("Unexpected error processing crop disease report #%s", report.id)
                report.status = "Failed"
                report.predicted_disease = None
                report.confidence_score = None
                report.explanation = (
                    "మీ పంట ఫోటోను విశ్లేషించేటప్పుడు సమస్య ఏర్పడింది. మీ ఫోటో సురక్షితంగా భద్రపరచబడింది. దయచేసి మళ్లీ ప్రయత్నించండి. / "
                    "Something went wrong while analyzing your crop photo. Your photo has been saved safely. Please try again later."
                )
                report.save()

            return redirect("crop_disease_report_detail", report_id=report.id)

    return render(request, "farmers/disease_detection.html", {
        "farmer": farmer,
        "farmer_crops": farmer_crops,
        "error": error,
        "supported_languages": SUPPORTED_LANGUAGES,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": True,
        "farmer_name": farmer.name,
        "is_gemini_configured": gemini_service.is_gemini_configured(),
    })


def crop_disease_report_detail(request, report_id):
    """
    Displays the analysis report for a specific disease detection request.
    Strictly isolated: only the owning farmer can view their own report.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.GET.get("lang") or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")
    if active_language:
        request.session["active_language"] = active_language

    report = CropDiseaseReport.objects.filter(id=report_id, farmer=farmer).first()
    if not report:
        raise Http404("Report not found or you do not have permission to view it.")

    parsed_explanation = gemini_service.parse_report_explanation(report.explanation)

    return render(request, "farmers/disease_report_detail.html", {
        "report": report,
        "parsed_explanation": parsed_explanation,
        "farmer": farmer,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": True,
        "farmer_name": farmer.name,
        "is_gemini_configured": gemini_service.is_gemini_configured(),
    })


def crop_disease_reports_history(request):
    """
    Displays history of disease detection reports for the authenticated farmer.
    """
    farmer, err_redirect = _get_authenticated_farmer_for_role(request)
    if err_redirect:
        return err_redirect

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.GET.get("lang") or request.session.get("active_language", selected_languages[0] if selected_languages else "Telugu")
    if active_language:
        request.session["active_language"] = active_language

    reports = CropDiseaseReport.objects.filter(farmer=farmer).order_by("-created_at")

    return render(request, "farmers/disease_reports_history.html", {
        "farmer": farmer,
        "reports": reports,
        "reports_count": reports.count(),
        "selected_languages": selected_languages,
        "active_language": active_language,
        "is_logged_in": True,
        "farmer_name": farmer.name,
    })


# ==============================================================================
# FARMER-TO-BUYER AGRICULTURAL MARKETPLACE
# ==============================================================================

def get_authenticated_farmer(request):
    """
    Retrieves the currently authenticated Farmer from session, or None.
    """
    farmer_id = request.session.get("farmer_id")
    if not farmer_id:
        return None
    return Farmer.objects.filter(id=farmer_id).first()


def get_authenticated_buyer(request):
    """
    Retrieves the currently authenticated Buyer from session, or None.
    """
    buyer_id = request.session.get("buyer_id")
    if not buyer_id:
        return None
    return Buyer.objects.filter(id=buyer_id, status="Active").first()


# ------------------------------------------------------------------------------
# Buyer Authentication & Accounts (Phase 2)
# ------------------------------------------------------------------------------

def _clear_buyer_otp_session(request):
    """Remove all active buyer OTP session keys to prevent reuse."""
    request.session.pop("buyer_otp", None)
    request.session.pop("buyer_otp_mobile", None)
    request.session.pop("buyer_otp_timestamp", None)
    request.session.pop("buyer_otp_attempts", None)


def buyer_request_otp(request):
    """
    AJAX endpoint to initiate mobile OTP generation for Buyer Registration.
    Enforces 10-digit validation, unicity check, 60s cooldown (same mobile),
    invalidates any previous OTP, and uses the existing SMS service.
    """
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Invalid request method."}, status=405)

    mobile = request.POST.get("mobile", "").strip()

    # Validate 10-digit mobile
    if not (len(mobile) == 10 and mobile.isdigit()):
        return JsonResponse({
            "success": False,
            "message": "దయచేసి సరైన 10 అంకెల మొబైల్ నంబర్ నమోదు చేయండి / Please enter a valid 10-digit mobile number."
        }, status=400)

    # Check if already registered
    if Buyer.objects.filter(mobile=mobile).exists():
        return JsonResponse({
            "success": False,
            "already_registered": True,
            "message": "ఈ మొబైల్ నంబర్ ఇప్పటికే కొనుగోలుదారుగా నమోదై ఉంది. దయచేసి లాగిన్ అవ్వండి. / This mobile number is already registered as a buyer. Please login."
        }, status=400)

    # Enforce 60-second cooldown when re-requesting for the same mobile number
    last_sent_time = request.session.get("buyer_otp_timestamp", 0)
    last_sent_mobile = request.session.get("buyer_otp_mobile")
    current_time = time.time()
    if last_sent_mobile == mobile and last_sent_time:
        elapsed = current_time - last_sent_time
        if elapsed < 60:
            remaining = int(60 - elapsed)
            return JsonResponse({
                "success": False,
                "cooldown_active": True,
                "cooldown_remaining": max(1, remaining),
                "message": f"దయచేసి మరొక OTP కోరడానికి {max(1, remaining)} సెకన్లు వేచి ఉండండి / Please wait {max(1, remaining)}s before requesting a new OTP."
            }, status=429)

    # Invalidate any previously issued OTP and verification state before issuing a fresh OTP
    _clear_buyer_otp_session(request)
    request.session.pop("buyer_verified_mobile", None)

    # Generate fresh 6-digit OTP
    otp = f"{random.randint(100000, 999999)}"

    # Dispatch via existing SMS service before persisting OTP as active
    sms_result = sms_service.send_buyer_otp_sms(mobile, otp)
    if not sms_result.get("sent") and not sms_result.get("is_development_mode"):
        return JsonResponse({
            "success": False,
            "message": sms_result.get(
                "message",
                "OTP పంపడం సాధ్యం కాలేదు. దయచేసి కొద్దిసేపటి తర్వాత మళ్లీ ప్రయత్నించండి / Failed to send OTP. Please try again later."
            ),
        }, status=502)

    # Save OTP metadata in session
    request.session["buyer_otp"] = otp
    request.session["buyer_otp_mobile"] = mobile
    request.session["buyer_otp_timestamp"] = current_time
    request.session["buyer_otp_attempts"] = 0

    return JsonResponse({
        "success": True,
        "mobile": mobile,
        "message": sms_result["message"],
        "is_development_mode": sms_result["is_development_mode"],
        "dev_otp": sms_result.get("dev_otp"),
        "cooldown": 60,
    })


def buyer_verify_otp(request):
    """
    AJAX endpoint to verify the OTP entered by the buyer during registration.
    Enforces expiry (5 minutes), attempt limits (max 5), constant-time comparison,
    and removes OTP metadata upon success/expiry/exhaustion to prevent reuse.
    """
    import hmac

    if request.method != "POST":
        return JsonResponse({"success": False, "message": "Invalid request method."}, status=405)

    entered_mobile = request.POST.get("mobile", "").strip()
    entered_otp = request.POST.get("otp", "").strip()

    saved_otp = request.session.get("buyer_otp")
    saved_mobile = request.session.get("buyer_otp_mobile")
    otp_timestamp = request.session.get("buyer_otp_timestamp", 0)
    attempts = request.session.get("buyer_otp_attempts", 0)

    if not saved_otp or not saved_mobile:
        return JsonResponse({
            "success": False,
            "expired": True,
            "message": "OTP కనుగొనబడలేదు. దయచేసి ముందుగా 'Request OTP' క్లిక్ చేయండి / No active OTP found. Please request an OTP first."
        }, status=400)

    if not (len(entered_otp) == 6 and entered_otp.isdigit()):
        return JsonResponse({
            "success": False,
            "message": "దయచేసి సరైన 6 అంకెల OTP నమోదు చేయండి / Please enter a valid 6-digit OTP."
        }, status=400)

    if entered_mobile != saved_mobile:
        return JsonResponse({
            "success": False,
            "message": "మొబైల్ నంబర్ సరిపోలడం లేదు. దయచేసి కొత్త OTPని అభ్యర్థించండి / Mobile number does not match requested OTP number."
        }, status=400)

    # Enforce 5-minute expiry (300 seconds)
    if not otp_timestamp or (time.time() - otp_timestamp > 300):
        _clear_buyer_otp_session(request)
        return JsonResponse({
            "success": False,
            "expired": True,
            "message": "OTP గడువు ముగిసింది (5 నిమిషాలు). దయచేసి కొత్త OTPని అభ్యర్థించండి / OTP has expired. Please request a new OTP."
        }, status=400)

    # Enforce max 5 attempts
    if attempts >= 5:
        _clear_buyer_otp_session(request)
        return JsonResponse({
            "success": False,
            "max_attempts": True,
            "message": "గరిష్ట ప్రయత్నాలు (5) ముగిశాయి. దయచేసి కొత్త OTPని అభ్యర్థించండి / Maximum verification attempts exceeded. Please request a new OTP."
        }, status=400)

    if hmac.compare_digest(entered_otp, str(saved_otp)):
        # OTP successfully verified — immediately clear OTP to prevent reuse
        request.session["buyer_verified_mobile"] = entered_mobile
        _clear_buyer_otp_session(request)
        return JsonResponse({
            "success": True,
            "message": "మొబైల్ నంబర్ విజయవంతంగా ధృవీకరించబడింది! / Mobile number verified successfully!",
            "verified_mobile": entered_mobile,
        })

    new_attempts = attempts + 1
    remaining = 5 - new_attempts
    if remaining <= 0:
        _clear_buyer_otp_session(request)
        return JsonResponse({
            "success": False,
            "max_attempts": True,
            "message": "గరిష్ట ప్రయత్నాలు (5) ముగిశాయి. దయచేసి కొత్త OTPని అభ్యర్థించండి / Maximum verification attempts exceeded. Please request a new OTP."
        }, status=400)

    request.session["buyer_otp_attempts"] = new_attempts
    return JsonResponse({
        "success": False,
        "message": f"తప్పు OTP. దయచేసి సరైన OTP నమోదు చేయండి (మిగిలిన అవకాశాలు: {remaining}) / Incorrect OTP. Attempts remaining: {remaining}."
    }, status=400)


def buyer_register(request):
    """
    Buyer registration page with secure password hashing and verified mobile OTP requirement.
    Enforces distinct role separation from farmers.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    def _render_reg(extra):
        ctx = {
            "business_type_choices": Buyer.BUSINESS_TYPE_CHOICES,
            "selected_languages": selected_languages,
            "active_language": active_language,
            "verified_mobile": request.session.get("buyer_verified_mobile", ""),
        }
        ctx.update(extra)
        return render(request, "farmers/buyer_register.html", ctx)

    if request.method == "POST":
        business_name = request.POST.get("business_name", "").strip()
        contact_name = request.POST.get("contact_name", "").strip()
        mobile = request.POST.get("mobile", "").strip()
        password = request.POST.get("password", "").strip()
        confirm_password = request.POST.get("confirm_password", "").strip()
        business_type = request.POST.get("business_type", "wholesaler").strip()
        state = request.POST.get("state", "").strip()
        district = request.POST.get("district", "").strip()
        village_or_town = request.POST.get("village_or_town", "").strip()
        business_address = request.POST.get("business_address", "").strip()
        pincode = request.POST.get("pincode", "").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()

        # Validations
        if not (business_name and contact_name and mobile and password and state and district and village_or_town):
            return _render_reg({
                "error": "దయచేసి అన్ని అవసరమైన వివరాలను నమోదు చేయండి / Please fill in all required fields.",
                "form_data": request.POST,
            })

        if not (len(mobile) == 10 and mobile.isdigit()):
            return _render_reg({
                "error": "దయచేసి సరైన 10 అంకెల మొబైల్ నంబర్ నమోదు చేయండి / Please enter a valid 10-digit mobile number.",
                "form_data": request.POST,
            })

        # CRITICAL: Verify mobile number was verified with OTP
        verified_mobile = request.session.get("buyer_verified_mobile")
        if not verified_mobile or verified_mobile != mobile:
            return _render_reg({
                "error": "దయచేసి రిజిస్ట్రేషన్ పూర్తి చేయడానికి మీ మొబైల్ నంబర్‌ను OTP ద్వారా ధృవీకరించండి / Please verify your mobile number with OTP before completing registration.",
                "form_data": request.POST,
            })

        if len(password) < 6:
            return _render_reg({
                "error": "పాస్‌వర్డ్ కనీసం 6 అక్షరాలు ఉండాలి / Password must be at least 6 characters long.",
                "form_data": request.POST,
            })

        if password != confirm_password:
            return _render_reg({
                "error": "పాస్‌వర్డ్‌లు సరిపోలడం లేదు / Passwords do not match. Please verify.",
                "form_data": request.POST,
            })

        # Validate coordinates if provided
        lat_val = None
        lon_val = None
        if lat_str and lon_str:
            is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
            if is_valid:
                lat_val = Decimal(str(f_lat))
                lon_val = Decimal(str(f_lon))
            else:
                return _render_reg({
                    "error": "చెల్లని లొకేషన్ కోఆర్డినేట్లు. దయచేసి మ్యాప్‌లో లొకేషన్‌ను మళ్లీ పిన్ చేయండి / Invalid coordinates. Please pin location on map again.",
                    "form_data": request.POST,
                })

        if Buyer.objects.filter(mobile=mobile).exists():
            return _render_reg({
                "error": "ఈ మొబైల్ నంబర్ ఇప్పటికే కొనుగోలుదారుగా నమోదై ఉంది. దయచేసి లాగిన్ అవ్వండి. / This mobile number is already registered as a buyer. Please login.",
                "already_registered": True,
                "form_data": request.POST,
            })

        # Create buyer with secure hashed password
        buyer = Buyer(
            business_name=business_name,
            contact_name=contact_name,
            mobile=mobile,
            business_type=business_type,
            state=state,
            district=district,
            village_or_town=village_or_town,
            business_address=business_address,
            pincode=pincode or None,
            latitude=lat_val,
            longitude=lon_val,
            status="Active"
        )
        buyer.set_password(password)
        buyer.save()

        # Clear OTP verification session keys
        request.session.pop("buyer_verified_mobile", None)
        _clear_buyer_otp_session(request)

        # Authenticate buyer session
        request.session["selected_role"] = "trader"
        request.session["buyer_id"] = buyer.id
        request.session["buyer_business_name"] = buyer.business_name
        request.session["buyer_contact_name"] = buyer.contact_name
        request.session["buyer_mobile"] = buyer.mobile
        request.session["buyer_latitude"] = str(buyer.latitude) if buyer.latitude else None
        request.session["buyer_longitude"] = str(buyer.longitude) if buyer.longitude else None

        return redirect("marketplace_browse")

    return _render_reg({
        "tr": get_translations(active_language),
    })


def buyer_login(request):
    """
    Secure password-based login for buyers/traders.
    """
    active_language = _get_session_language(request)
    selected_languages = request.session.get("selected_languages", [active_language])
    tr = get_translations(active_language)
    next_url = request.GET.get("next") or request.POST.get("next") or ""

    if request.method == "POST":
        mobile = request.POST.get("mobile", "").strip()
        password = request.POST.get("password", "").strip()

        if not (mobile and password):
            return render(request, "farmers/buyer_login.html", {
                "error": tr["trader_err_missing"],
                "mobile": mobile,
                "next": next_url,
                "selected_languages": selected_languages,
                "active_language": active_language,
                "tr": tr,
            })

        buyer = Buyer.objects.filter(mobile=mobile).first()
        if not buyer or not buyer.check_password(password):
            return render(request, "farmers/buyer_login.html", {
                "error": tr["trader_err_invalid"],
                "mobile": mobile,
                "next": next_url,
                "selected_languages": selected_languages,
                "active_language": active_language,
                "tr": tr,
            })

        if buyer.status != "Active":
            return render(request, "farmers/buyer_login.html", {
                "error": tr["trader_err_suspended"],
                "mobile": mobile,
                "next": next_url,
                "selected_languages": selected_languages,
                "active_language": active_language,
                "tr": tr,
            })

        # Successful login
        request.session["selected_role"] = "trader"
        request.session["buyer_id"] = buyer.id
        request.session["buyer_business_name"] = buyer.business_name
        request.session["buyer_contact_name"] = buyer.contact_name
        request.session["buyer_mobile"] = buyer.mobile
        request.session["buyer_latitude"] = str(buyer.latitude) if buyer.latitude else None
        request.session["buyer_longitude"] = str(buyer.longitude) if buyer.longitude else None

        if next_url:
            return redirect(next_url)
        return redirect("marketplace_browse")

    return render(request, "farmers/buyer_login.html", {
        "next": next_url,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "tr": tr,
    })


def buyer_logout(request):
    """
    Logs out the authenticated buyer.
    """
    request.session.pop("buyer_id", None)
    request.session.pop("buyer_business_name", None)
    request.session.pop("buyer_contact_name", None)
    request.session.pop("buyer_mobile", None)
    request.session.pop("buyer_latitude", None)
    request.session.pop("buyer_longitude", None)
    return redirect("marketplace_browse")


def buyer_profile(request):
    """
    Buyer profile & location completion/update view.
    Allows buyers to view and pin/update their business, warehouse, or mandi location on an interactive map.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")
    success_message = None
    error_message = None

    if request.method == "POST":
        business_name = request.POST.get("business_name", "").strip()
        contact_name = request.POST.get("contact_name", "").strip()
        business_type = request.POST.get("business_type", "").strip()
        state = request.POST.get("state", "").strip()
        district = request.POST.get("district", "").strip()
        village_or_town = request.POST.get("village_or_town", "").strip()
        business_address = request.POST.get("business_address", "").strip()
        pincode = request.POST.get("pincode", "").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()

        if business_name:
            buyer.business_name = business_name
        if contact_name:
            buyer.contact_name = contact_name
        if business_type:
            buyer.business_type = business_type
        if state:
            buyer.state = state
        if district:
            buyer.district = district
        if village_or_town:
            buyer.village_or_town = village_or_town
        buyer.business_address = business_address or None
        buyer.pincode = pincode or None

        if lat_str and lon_str:
            is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
            if is_valid:
                buyer.latitude = Decimal(str(f_lat))
                buyer.longitude = Decimal(str(f_lon))
            else:
                error_message = "చెల్లని అక్షాంశం లేదా రేఖాంశం. దయచేసి మ్యాప్‌లో లొకేషన్‌ను మళ్లీ పిన్ చేయండి / Invalid coordinates. Please pin location on map again."

        if not error_message:
            buyer.save()
            request.session["buyer_business_name"] = buyer.business_name
            request.session["buyer_contact_name"] = buyer.contact_name
            request.session["buyer_latitude"] = str(buyer.latitude) if buyer.latitude else None
            request.session["buyer_longitude"] = str(buyer.longitude) if buyer.longitude else None
            success_message = "మీ వ్యాపార లొకేషన్ వివరాలు విజయవంతంగా భద్రపరచబడ్డాయి! / Business location saved successfully!"

    return render(request, "farmers/buyer_profile.html", {
        "buyer": buyer,
        "business_type_choices": Buyer.BUSINESS_TYPE_CHOICES,
        "selected_languages": selected_languages,
        "active_language": active_language,
        "success_message": success_message,
        "error_message": error_message,
        "is_buyer_logged_in": True,
        "buyer_business_name": buyer.business_name,
    })



# ------------------------------------------------------------------------------
# Farmer's Sell Your Crop & Listings (Phase 3)
# ------------------------------------------------------------------------------

def sell_crop(request):
    """
    Farmer's "Sell Your Crop" page.
    Allows farmers to list crops for sale with quantities, units, and expected price.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    # Fetch registered crops of this farmer
    registered_crops = FarmerCrop.objects.filter(farmer=farmer).order_by("-created_date")

    if request.method == "POST":
        crop_choice = request.POST.get("crop_choice", "").strip()
        custom_crop_name = request.POST.get("custom_crop_name", "").strip()
        quantity_str = request.POST.get("quantity", "").strip()
        quantity_unit = request.POST.get("quantity_unit", "quintal").strip()
        expected_price_str = request.POST.get("expected_price", "").strip()
        quality_grade = request.POST.get("quality_grade", "").strip()
        harvest_date_str = request.POST.get("harvest_date", "").strip()
        state = request.POST.get("state", farmer.state).strip()
        district = request.POST.get("district", farmer.district).strip()
        market_location = request.POST.get("market_location", farmer.village).strip()
        crop_photo = request.FILES.get("crop_photo")

        # Determine crop name and link
        linked_crop = None
        crop_name = ""
        if crop_choice and crop_choice != "custom":
            try:
                linked_crop = FarmerCrop.objects.get(id=int(crop_choice), farmer=farmer)
                crop_name = linked_crop.crop_name
            except (FarmerCrop.DoesNotExist, ValueError):
                pass

        if not crop_name:
            crop_name = custom_crop_name

        if not crop_name:
            return render(request, "farmers/sell_crop.html", {
                "error": "దయచేసి పంట పేరును ఎంచుకోండి లేదా నమోదు చేయండి / Please select or enter a crop name.",
                "farmer": farmer,
                "registered_crops": registered_crops,
                "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                "selected_languages": selected_languages,
                "active_language": active_language,
            })

        # Validate quantity
        try:
            quantity = Decimal(quantity_str)
            if quantity <= 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError, TypeError):
            return render(request, "farmers/sell_crop.html", {
                "error": "దయచేసి సరైన పరిమాణాన్ని నమోదు చేయండి (0 కంటే ఎక్కువ) / Please enter a valid quantity greater than zero.",
                "farmer": farmer,
                "registered_crops": registered_crops,
                "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                "selected_languages": selected_languages,
                "active_language": active_language,
            })

        # Validate expected price
        try:
            expected_price = Decimal(expected_price_str)
            if expected_price <= 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError, TypeError):
            return render(request, "farmers/sell_crop.html", {
                "error": "దయచేసి సరైన ధరను నమోదు చేయండి (0 కంటే ఎక్కువ) / Please enter a valid expected price per unit.",
                "farmer": farmer,
                "registered_crops": registered_crops,
                "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                "selected_languages": selected_languages,
                "active_language": active_language,
            })

        # Validate location
        if not (state and district and market_location):
            return render(request, "farmers/sell_crop.html", {
                "error": "దయచేసి రాష్ట్రం, జిల్లా మరియు మార్కెట్ / గ్రామం వివరాలు నమోదు చేయండి / Please enter location details.",
                "farmer": farmer,
                "registered_crops": registered_crops,
                "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                "selected_languages": selected_languages,
                "active_language": active_language,
            })

        # Validate harvest date if provided
        harvest_date = None
        if harvest_date_str:
            try:
                harvest_date = datetime.strptime(harvest_date_str, "%Y-%m-%d").date()
            except ValueError:
                harvest_date = None

        # Validate crop photo if provided
        if crop_photo:
            valid_extensions = [".jpg", ".jpeg", ".png", ".webp"]
            ext = os.path.splitext(crop_photo.name)[1].lower()
            if ext not in valid_extensions:
                return render(request, "farmers/sell_crop.html", {
                    "error": "చెల్లని ఫోటో ఫార్మాట్. కేవలం JPG, PNG, WEBP మాత్రమే అనుమతించబడతాయి / Invalid image format. Only JPG, PNG, WEBP are accepted.",
                    "farmer": farmer,
                    "registered_crops": registered_crops,
                    "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                    "selected_languages": selected_languages,
                    "active_language": active_language,
                })
            if crop_photo.size > 5 * 1024 * 1024:
                return render(request, "farmers/sell_crop.html", {
                    "error": "ఫోటో పరిమాణం 5MB లోపు ఉండాలి / Image file size must be less than 5MB.",
                    "farmer": farmer,
                    "registered_crops": registered_crops,
                    "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
                    "selected_languages": selected_languages,
                    "active_language": active_language,
                })

        # Determine pickup location
        pickup_location_type = request.POST.get("pickup_location_type", "saved" if farmer.has_location else "custom").strip()
        pickup_address = request.POST.get("pickup_address", "").strip()
        pickup_pincode = request.POST.get("pickup_pincode", "").strip()
        pickup_lat_str = request.POST.get("pickup_latitude", "").strip()
        pickup_lon_str = request.POST.get("pickup_longitude", "").strip()

        listing_lat = None
        listing_lon = None
        use_farmer_loc = False

        if pickup_location_type == "saved" and farmer.has_location:
            use_farmer_loc = True
            listing_lat = farmer.latitude
            listing_lon = farmer.longitude
            if not pickup_address:
                pickup_address = farmer.address or farmer.village
            if not pickup_pincode:
                pickup_pincode = farmer.pincode
        else:
            if pickup_lat_str and pickup_lon_str:
                is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(pickup_lat_str, pickup_lon_str)
                if is_valid:
                    listing_lat = Decimal(str(f_lat))
                    listing_lon = Decimal(str(f_lon))

        # Create listing with pickup location without changing farmer's profile
        listing = CropListing.objects.create(
            farmer=farmer,
            farmer_crop=linked_crop,
            crop_name=crop_name,
            quantity=quantity,
            quantity_unit=quantity_unit,
            expected_price_per_unit=expected_price,
            quality_grade=quality_grade or None,
            harvest_date=harvest_date,
            state=state,
            district=district,
            market_location=market_location,
            latitude=listing_lat,
            longitude=listing_lon,
            pickup_address=pickup_address or None,
            pincode=pickup_pincode or None,
            use_farmer_location=use_farmer_loc,
            crop_photo=crop_photo,
            status="Active"
        )

        return redirect("farmer_my_listings")

    return render(request, "farmers/sell_crop.html", {
        "farmer": farmer,
        "registered_crops": registered_crops,
        "quantity_unit_choices": CropListing.QUANTITY_UNIT_CHOICES,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def farmer_my_listings(request):
    """
    Farmer's dashboard displaying all their crop listings and active status.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    listings = CropListing.objects.filter(farmer=farmer).prefetch_related("offers").order_by("-created_at")

    return render(request, "farmers/farmer_my_listings.html", {
        "farmer": farmer,
        "listings": listings,
        "listings_count": listings.count(),
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def close_crop_listing(request, listing_id):
    """
    Allows a farmer to manually close an active listing.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    if request.method == "POST":
        listing = get_object_or_404(CropListing, id=listing_id, farmer=farmer)
        listing.status = "Closed"
        listing.save()

    return redirect("farmer_my_listings")


# ------------------------------------------------------------------------------
# Buyer Marketplace Browsing & Offers (Phase 4)
# ------------------------------------------------------------------------------

def marketplace_browse(request):
    """
    Marketplace browse page. Authenticated buyers and visitors can browse active listings,
    search by crop name, and filter by state, district, price, and quantity.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    buyer = get_authenticated_buyer(request)
    farmer = get_authenticated_farmer(request)

    # Base active listings
    listings_qs = CropListing.objects.filter(status="Active").select_related("farmer").prefetch_related("offers")

    # Search query
    q = request.GET.get("q", "").strip()
    if q:
        listings_qs = listings_qs.filter(
            Q(crop_name__icontains=q) |
            Q(market_location__icontains=q) |
            Q(district__icontains=q) |
            Q(quality_grade__icontains=q)
        )

    # State filter
    state_filter = request.GET.get("state", "").strip()
    if state_filter:
        listings_qs = listings_qs.filter(state__iexact=state_filter)

    # District filter
    district_filter = request.GET.get("district", "").strip()
    if district_filter:
        listings_qs = listings_qs.filter(district__iexact=district_filter)

    # Min price filter
    min_price = request.GET.get("min_price", "").strip()
    if min_price:
        try:
            listings_qs = listings_qs.filter(expected_price_per_unit__gte=Decimal(min_price))
        except (InvalidOperation, ValueError):
            pass

    # Max price filter
    max_price = request.GET.get("max_price", "").strip()
    if max_price:
        try:
            listings_qs = listings_qs.filter(expected_price_per_unit__lte=Decimal(max_price))
        except (InvalidOperation, ValueError):
            pass

    # Min quantity filter
    min_quantity = request.GET.get("min_quantity", "").strip()
    if min_quantity:
        try:
            listings_qs = listings_qs.filter(quantity__gte=Decimal(min_quantity))
        except (InvalidOperation, ValueError):
            pass

    # Sorting
    sort_by = request.GET.get("sort_by", "latest")
    if sort_by == "price_asc":
        listings_qs = listings_qs.order_by("expected_price_per_unit")
    elif sort_by == "price_desc":
        listings_qs = listings_qs.order_by("-expected_price_per_unit")
    elif sort_by == "quantity_desc":
        listings_qs = listings_qs.order_by("-quantity")
    else:
        listings_qs = listings_qs.order_by("-created_at")

    # Distinct states & districts for filter dropdowns
    available_states = CropListing.objects.filter(status="Active").values_list("state", flat=True).distinct()
    available_districts = CropListing.objects.filter(status="Active").values_list("district", flat=True).distinct()

    # Calculate distance for authenticated buyer or farmer if location is known
    user_lat = None
    user_lon = None
    if buyer and buyer.has_location:
        user_lat = float(buyer.latitude)
        user_lon = float(buyer.longitude)
    elif farmer and farmer.has_location:
        user_lat = float(farmer.latitude)
        user_lon = float(farmer.longitude)

    listings_list = list(listings_qs)
    for item in listings_list:
        coords = item.effective_coordinates
        if user_lat is not None and user_lon is not None and coords:
            item.distance_km = geocoding_service.haversine_distance(
                user_lat, user_lon, coords[0], coords[1]
            )
        else:
            item.distance_km = None

    if sort_by == "distance" and user_lat is not None:
        listings_list.sort(key=lambda x: (x.distance_km is None, x.distance_km if x.distance_km is not None else float("inf")))

    return render(request, "farmers/marketplace_browse.html", {
        "listings": listings_list,
        "listings_count": len(listings_list),
        "buyer": buyer,
        "farmer": farmer,
        "user_has_location": bool(user_lat is not None and user_lon is not None),
        "q": q,
        "selected_state": state_filter,
        "selected_district": district_filter,
        "min_price": min_price,
        "max_price": max_price,
        "min_quantity": min_quantity,
        "sort_by": sort_by,
        "available_states": sorted(set(s for s in available_states if s)),
        "available_districts": sorted(set(d for d in available_districts if d)),
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def marketplace_listing_detail(request, listing_id):
    """
    Details of a specific crop listing with offer submission for authenticated buyers.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    listing = get_object_or_404(
        CropListing.objects.select_related("farmer").prefetch_related("offers"),
        id=listing_id
    )

    buyer = get_authenticated_buyer(request)
    farmer = get_authenticated_farmer(request)

    # Check if buyer already has an offer on this listing
    existing_offer = None
    if buyer:
        existing_offer = listing.offers.filter(buyer=buyer).first()

    # Is the logged-in farmer the owner of this listing?
    is_owner = bool(farmer and listing.farmer_id == farmer.id)

    # Compute distance if buyer or farmer has saved coordinates
    listing_coords = listing.effective_coordinates
    user_distance_km = None
    user_has_location = False
    if buyer and buyer.has_location and listing_coords:
        user_distance_km = geocoding_service.haversine_distance(
            float(buyer.latitude), float(buyer.longitude), listing_coords[0], listing_coords[1]
        )
        user_has_location = True
    elif farmer and farmer.has_location and listing_coords:
        user_distance_km = geocoding_service.haversine_distance(
            float(farmer.latitude), float(farmer.longitude), listing_coords[0], listing_coords[1]
        )
        user_has_location = True

    # Privacy check: precise street/door address is protected until explicitly authorized (owner or accepted offer)
    is_authorized_for_precise = bool(
        is_owner or (existing_offer and existing_offer.status == "Accepted")
    )

    # If unauthorized, blur/generalize coordinates to area level (~1.1 km) for circle display
    display_coords = listing_coords
    if listing_coords and not is_authorized_for_precise:
        display_coords = (round(listing_coords[0], 2), round(listing_coords[1], 2))

    return render(request, "farmers/marketplace_listing_detail.html", {
        "listing": listing,
        "listing_coords": display_coords,
        "user_distance_km": user_distance_km,
        "user_has_location": user_has_location,
        "is_authorized_for_precise": is_authorized_for_precise,
        "buyer": buyer,
        "farmer": farmer,
        "is_owner": is_owner,
        "existing_offer": existing_offer,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def submit_buyer_offer(request, listing_id):
    """
    Validates and creates a new buyer offer for an active crop listing.
    Enforces positive price, quantity within available stock, and role-based checks.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect(f"/marketplace/buyer/login/?next=/marketplace/listing/{listing_id}/")

    if request.method != "POST":
        return redirect("marketplace_listing_detail", listing_id=listing_id)

    listing = get_object_or_404(CropListing, id=listing_id)

    # Listing must be active
    if listing.status != "Active":
        return render(request, "farmers/marketplace_listing_detail.html", {
            "listing": listing,
            "buyer": buyer,
            "error": "ఈ లిస్టింగ్ ప్రస్తుతం ఆఫర్లను స్వీకరించడం లేదు (ముగిసింది లేదా విక్రయించబడింది) / This listing is no longer active for new offers.",
        })

    price_str = request.POST.get("offered_price_per_unit", "").strip()
    qty_str = request.POST.get("quantity_requested", "").strip()
    message = request.POST.get("message", "").strip()

    # Validate price
    try:
        offered_price = Decimal(price_str)
        if offered_price <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError, TypeError):
        return render(request, "farmers/marketplace_listing_detail.html", {
            "listing": listing,
            "buyer": buyer,
            "error": "దయచేసి సరైన ఆఫర్ ధరను నమోదు చేయండి (0 కంటే ఎక్కువ) / Please enter a valid offered price greater than zero.",
        })

    # Validate quantity
    try:
        quantity_requested = Decimal(qty_str)
        if quantity_requested <= 0:
            raise InvalidOperation
        if quantity_requested > listing.quantity:
            return render(request, "farmers/marketplace_listing_detail.html", {
                "listing": listing,
                "buyer": buyer,
                "error": f"అభ్యర్థించిన పరిమాణం అందుబాటులో ఉన్న పరిమాణం ({listing.quantity} {listing.quantity_unit}) కంటే ఎక్కువ ఉండకూడదు / Requested quantity cannot exceed available quantity ({listing.quantity} {listing.quantity_unit}).",
            })
    except (InvalidOperation, ValueError, TypeError):
        return render(request, "farmers/marketplace_listing_detail.html", {
            "listing": listing,
            "buyer": buyer,
            "error": "దయచేసి సరైన పరిమాణాన్ని నమోదు చేయండి / Please enter a valid quantity.",
        })

    # Check if this buyer already has a pending offer on this listing
    existing_offer = BuyerOffer.objects.filter(buyer=buyer, crop_listing=listing, status="Pending").first()
    if existing_offer:
        # Update existing offer
        existing_offer.offered_price_per_unit = offered_price
        existing_offer.quantity_requested = quantity_requested
        existing_offer.message = message
        existing_offer.save()
    else:
        # Create fresh offer
        BuyerOffer.objects.create(
            buyer=buyer,
            crop_listing=listing,
            offered_price_per_unit=offered_price,
            quantity_requested=quantity_requested,
            message=message or None,
            status="Pending"
        )

    return redirect("buyer_my_offers")


def buyer_my_offers(request):
    """
    Buyer dashboard displaying their submitted offers, statuses, and contact details upon acceptance.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    offers = BuyerOffer.objects.filter(buyer=buyer).select_related(
        "crop_listing", "crop_listing__farmer"
    ).order_by("-created_at")

    return render(request, "farmers/buyer_my_offers.html", {
        "buyer": buyer,
        "offers": offers,
        "offers_count": offers.count(),
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def buyer_withdraw_offer(request, offer_id):
    """
    Allows a buyer to withdraw their pending offer.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    if request.method == "POST":
        offer = get_object_or_404(BuyerOffer, id=offer_id, buyer=buyer)
        if offer.status == "Pending":
            offer.status = "Withdrawn"
            offer.save()

    return redirect("buyer_my_offers")


# ------------------------------------------------------------------------------
# Farmer's "Find Buyers at Best Price" Dashboard (Phase 5 & 6)
# ------------------------------------------------------------------------------

def farmer_best_offers_dashboard(request):
    """
    Farmer's 'Find Buyers at Best Price' dashboard.
    Displays all listings owned by the farmer, sorts buyer offers by price descending,
    highlights the highest offer, compares quantities and locations, and allows safe acceptance.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    # Fetch listings owned by this farmer
    listings = CropListing.objects.filter(farmer=farmer).prefetch_related("offers__buyer").order_by("-created_at")

    # Group listings with sorted offers
    listings_data = []
    total_active_offers = 0

    for listing in listings:
        all_offers = list(listing.offers.all().order_by("-offered_price_per_unit"))
        active_offers = [o for o in all_offers if o.status in ["Pending", "Accepted"]]
        total_active_offers += len([o for o in all_offers if o.status == "Pending"])

        highest_offer = active_offers[0] if active_offers else None

        listings_data.append({
            "listing": listing,
            "offers": all_offers,
            "highest_offer": highest_offer,
            "has_offers": len(all_offers) > 0,
        })

    return render(request, "farmers/farmer_best_offers.html", {
        "farmer": farmer,
        "listings_data": listings_data,
        "total_active_offers": total_active_offers,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def farmer_accept_offer(request, offer_id):
    """
    Farmer accepts a buyer offer.
    Uses atomic transaction to mark offer as Accepted, listing as Sold,
    and cleanly marks remaining pending offers on this listing as Rejected.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    if request.method != "POST":
        return redirect("farmer_best_offers_dashboard")

    offer = get_object_or_404(
        BuyerOffer.objects.select_related("crop_listing"),
        id=offer_id
    )

    # Security check: listing must belong to this authenticated farmer
    if offer.crop_listing.farmer_id != farmer.id:
        return HttpResponseForbidden("ఈ ఆఫర్‌ను ఆమోదించడానికి మీకు అనుమతి లేదు / You are not authorized to accept this offer.")

    if offer.status != "Pending":
        return redirect("farmer_best_offers_dashboard")

    # Atomic transaction
    with transaction.atomic():
        # Lock listing and offer rows
        listing = CropListing.objects.select_for_update().get(id=offer.crop_listing_id)
        target_offer = BuyerOffer.objects.select_for_update().get(id=offer.id)

        # Mark chosen offer as Accepted
        target_offer.status = "Accepted"
        target_offer.save()

        # Update listing status to Sold
        listing.status = "Sold"
        listing.save()

        # Mark other pending offers for this listing as Rejected
        BuyerOffer.objects.filter(
            crop_listing=listing,
            status="Pending"
        ).exclude(id=target_offer.id).update(status="Rejected")

    return redirect("farmer_best_offers_dashboard")


def farmer_reject_offer(request, offer_id):
    """
    Farmer rejects a buyer offer.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    if request.method != "POST":
        return redirect("farmer_best_offers_dashboard")

    offer = get_object_or_404(
        BuyerOffer.objects.select_related("crop_listing"),
        id=offer_id
    )

    # Security check: listing must belong to this authenticated farmer
    if offer.crop_listing.farmer_id != farmer.id:
        return HttpResponseForbidden("ఈ ఆఫర్‌ను తిరస్కరించడానికి మీకు అనుమతి లేదు / You are not authorized to reject this offer.")

    if offer.status == "Pending":
        offer.status = "Rejected"
        offer.save()

    return redirect("farmer_best_offers_dashboard")


# ==============================================================================
# Buyer Crop Requirements & Farmer Responses (Phase 6)
# ==============================================================================

def buyer_post_requirement(request):
    """
    Allows authenticated buyers to post a new crop requirement specifying the crop,
    quantity, unit, maximum budget price per unit, quality, preferred date, and delivery location.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("/marketplace/buyer/login/?next=/marketplace/buyer/requirements/post/")

    error = None
    today_str = date.today().strftime("%Y-%m-%d")

    if request.method == "POST":
        crop_name = request.POST.get("crop_name", "").strip()
        quantity_str = request.POST.get("quantity", "").strip()
        quantity_unit = request.POST.get("quantity_unit", "quintal").strip()
        max_price_str = request.POST.get("max_price_per_unit", "").strip()
        quality_grade = request.POST.get("quality_grade", "").strip()
        preferred_date_str = request.POST.get("preferred_date", "").strip()
        location_type = request.POST.get("location_type", "saved" if buyer.has_location else "custom").strip()
        state = request.POST.get("state", "").strip()
        district = request.POST.get("district", "").strip()
        village_or_town = request.POST.get("village_or_town", "").strip()
        delivery_address = request.POST.get("delivery_address", "").strip()
        pincode = request.POST.get("pincode", "").strip()
        lat_str = request.POST.get("latitude", "").strip()
        lon_str = request.POST.get("longitude", "").strip()
        additional_notes = request.POST.get("additional_notes", "").strip()

        # Validation
        if not crop_name:
            error = "దయచేసి పంట పేరు నమోదు చేయండి / Please enter the crop name."

        quantity = None
        if not error:
            try:
                quantity = Decimal(quantity_str)
                if quantity <= 0:
                    error = "పరిమాణం 0 కంటే ఎక్కువగా ఉండాలి / Quantity must be greater than 0."
                elif quantity > Decimal("9999999.99"):
                    error = "పరిమాణం సరైన పరిమితిలో ఉండాలి / Quantity exceeds maximum allowable limit."
            except (InvalidOperation, ValueError, TypeError):
                error = "దయచేసి సరైన సంఖ్యలో పరిమాణం నమోదు చేయండి / Please enter a valid decimal number for quantity."

        if quantity_unit not in ["kg", "quintal", "tonne"]:
            quantity_unit = "quintal"

        max_price = None
        if not error:
            try:
                max_price = Decimal(max_price_str)
                if max_price <= 0:
                    error = "గరిష్ట బడ్జెట్ ధర 0 కంటే ఎక్కువగా ఉండాలి / Maximum price must be greater than 0."
                elif max_price > Decimal("9999999.99"):
                    error = "ధర సరైన పరిమితిలో ఉండాలి / Price exceeds maximum allowable limit."
            except (InvalidOperation, ValueError, TypeError):
                error = "దయచేసి సరైన సంఖ్యలో ధర నమోదు చేయండి / Please enter a valid decimal number for price."

        preferred_date = None
        if not error and preferred_date_str:
            try:
                preferred_date = datetime.strptime(preferred_date_str, "%Y-%m-%d").date()
                if preferred_date < date.today():
                    error = "ప్రాధాన్యత తేదీ గతం కాకూడదు / Preferred date cannot be in the past."
            except ValueError:
                error = "దయచేసి సరైన తేదీని ఎంచుకోండి (YYYY-MM-DD) / Please select a valid date."

        use_buyer_loc = False
        req_lat = None
        req_lon = None

        if not error:
            if location_type == "saved" and buyer.has_location:
                use_buyer_loc = True
                req_lat = buyer.latitude
                req_lon = buyer.longitude
                state = state or buyer.state
                district = district or buyer.district
                village_or_town = village_or_town or buyer.village_or_town
                delivery_address = delivery_address or buyer.business_address
                pincode = pincode or buyer.pincode
            else:
                if not (state and district and village_or_town):
                    error = "దయచేసి డెలివరీ లేదా పికప్ కోసం రాష్ట్రం, జిల్లా మరియు ప్రాంతం నమోదు చేయండి / Please enter location details."
                elif lat_str and lon_str:
                    is_valid, f_lat, f_lon = geocoding_service.validate_coordinates(lat_str, lon_str)
                    if is_valid:
                        req_lat = Decimal(str(f_lat))
                        req_lon = Decimal(str(f_lon))

        if not error:
            requirement = BuyerCropRequirement.objects.create(
                buyer=buyer,
                crop_name=crop_name,
                quantity=quantity,
                quantity_unit=quantity_unit,
                max_price_per_unit=max_price,
                quality_grade=quality_grade or None,
                preferred_date=preferred_date,
                state=state,
                district=district,
                village_or_town=village_or_town,
                delivery_address=delivery_address or None,
                latitude=req_lat,
                longitude=req_lon,
                pincode=pincode or None,
                use_buyer_location=use_buyer_loc,
                additional_notes=additional_notes or None,
                status="Open"
            )
            return redirect("buyer_my_requirements")

    # GET request defaults
    return render(request, "farmers/buyer_post_requirement.html", {
        "buyer": buyer,
        "error": error,
        "quantity_unit_choices": BuyerCropRequirement.QUANTITY_UNIT_CHOICES,
        "today_str": today_str,
        "form_data": request.POST if request.method == "POST" else {},
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def buyer_my_requirements(request):
    """
    Displays all crop requirements published by the currently authenticated buyer.
    Allows filtering by status and quick actions to view responses or close requirements.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("/marketplace/buyer/login/?next=/marketplace/buyer/requirements/")

    status_filter = request.GET.get("status", "all").strip()
    requirements_qs = BuyerCropRequirement.objects.filter(buyer=buyer).prefetch_related("responses__farmer")

    if status_filter in ["Open", "Matched", "Fulfilled", "Closed"]:
        requirements_qs = requirements_qs.filter(status=status_filter)

    requirements = requirements_qs.order_by("-created_at")

    # Counts
    counts = {
        "all": BuyerCropRequirement.objects.filter(buyer=buyer).count(),
        "open": BuyerCropRequirement.objects.filter(buyer=buyer, status="Open").count(),
        "matched": BuyerCropRequirement.objects.filter(buyer=buyer, status="Matched").count(),
        "fulfilled": BuyerCropRequirement.objects.filter(buyer=buyer, status="Fulfilled").count(),
        "closed": BuyerCropRequirement.objects.filter(buyer=buyer, status="Closed").count(),
    }

    return render(request, "farmers/buyer_my_requirements.html", {
        "buyer": buyer,
        "requirements": requirements,
        "status_filter": status_filter,
        "counts": counts,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def buyer_close_requirement(request, requirement_id):
    """
    Allows a buyer to close their requirement when no longer needed.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    if request.method != "POST":
        return redirect("buyer_my_requirements")

    requirement = get_object_or_404(BuyerCropRequirement, id=requirement_id, buyer=buyer)
    if requirement.status in ["Open", "Matched"]:
        requirement.status = "Closed"
        requirement.save()

    return redirect("buyer_my_requirements")


def buyer_requirement_responses(request, requirement_id):
    """
    Buyer dashboard comparing all supply responses submitted by farmers for a specific requirement.
    Sorted by lowest offered price first by default, with quantity, quality, and location comparison.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect(f"/marketplace/buyer/login/?next=/marketplace/buyer/requirement/{requirement_id}/responses/")

    requirement = get_object_or_404(
        BuyerCropRequirement.objects.prefetch_related("responses__farmer"),
        id=requirement_id,
        buyer=buyer
    )

    sort_by = request.GET.get("sort_by", "price_asc")
    responses_qs = requirement.responses.select_related("farmer")

    if sort_by == "price_desc":
        responses_qs = responses_qs.order_by("-offered_price_per_unit", "-created_at")
    elif sort_by == "quantity_desc":
        responses_qs = responses_qs.order_by("-quantity", "-created_at")
    elif sort_by == "date_desc":
        responses_qs = responses_qs.order_by("-created_at")
    else:  # price_asc (Default: lowest price first)
        responses_qs = responses_qs.order_by("offered_price_per_unit", "-created_at")

    responses_list = list(responses_qs)

    # Compute distances to each farmer if coordinates exist
    buyer_coords = requirement.effective_coordinates or (
        (float(buyer.latitude), float(buyer.longitude)) if buyer.has_location else None
    )

    for resp in responses_list:
        resp.distance_km = None
        if buyer_coords and resp.farmer.has_location:
            resp.distance_km = geocoding_service.haversine_distance(
                buyer_coords[0], buyer_coords[1],
                float(resp.farmer.latitude), float(resp.farmer.longitude)
            )

    return render(request, "farmers/buyer_requirement_responses.html", {
        "buyer": buyer,
        "requirement": requirement,
        "responses": responses_list,
        "responses_count": len(responses_list),
        "sort_by": sort_by,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def buyer_accept_response(request, response_id):
    """
    Buyer accepts a farmer's supply response using an atomic database transaction.
    Updates response to 'Accepted', recalculates fulfilled quantity, and marks requirement
    as 'Fulfilled' if total quantity met, or 'Matched' if partially met.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    if request.method != "POST":
        return redirect("buyer_my_requirements")

    response = get_object_or_404(
        FarmerSupplyResponse.objects.select_related("requirement"),
        id=response_id
    )

    # Security check: requirement must belong to this buyer
    if response.requirement.buyer_id != buyer.id:
        return HttpResponseForbidden("ఈ స్పందనను ఆమోదించడానికి మీకు అనుమతి లేదు / You are not authorized to accept this response.")

    if response.status != "Pending":
        return redirect("buyer_requirement_responses", requirement_id=response.requirement_id)

    # Prevent accepting on already closed requirement
    if response.requirement.status == "Closed":
        return redirect("buyer_requirement_responses", requirement_id=response.requirement_id)

    with transaction.atomic():
        target_resp = FarmerSupplyResponse.objects.select_for_update().get(id=response.id)
        requirement = BuyerCropRequirement.objects.select_for_update().get(id=response.requirement_id)

        target_resp.status = "Accepted"
        target_resp.save()

        # Recalculate total accepted quantity
        from django.db.models import Sum
        accepted_total = FarmerSupplyResponse.objects.filter(
            requirement=requirement,
            status="Accepted"
        ).aggregate(Sum("quantity"))["quantity__sum"] or Decimal("0")

        if accepted_total >= requirement.quantity:
            requirement.status = "Fulfilled"
        else:
            requirement.status = "Matched"
        requirement.save()

    return redirect("buyer_requirement_responses", requirement_id=response.requirement_id)


def buyer_reject_response(request, response_id):
    """
    Buyer rejects a farmer's supply response.
    """
    buyer = get_authenticated_buyer(request)
    if not buyer:
        return redirect("buyer_login")

    if request.method != "POST":
        return redirect("buyer_my_requirements")

    response = get_object_or_404(
        FarmerSupplyResponse.objects.select_related("requirement"),
        id=response_id
    )

    if response.requirement.buyer_id != buyer.id:
        return HttpResponseForbidden("ఈ స్పందనను తిరస్కరించడానికి మీకు అనుమతి లేదు / You are not authorized to reject this response.")

    if response.status == "Pending":
        response.status = "Rejected"
        response.save()

    return redirect("buyer_requirement_responses", requirement_id=response.requirement_id)


# ------------------------------------------------------------------------------
# Farmer: Discover Buyer Requirements & Submit Responses
# ------------------------------------------------------------------------------

def farmer_buyer_requirements(request):
    """
    Marketplace page where authenticated farmers can browse open buyer crop requirements,
    search by crop name, filter by location and price, and discover buyer demand.
    Shows buyer's maximum price per unit clearly labeled as a stated budget limit.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("/login/?next=/marketplace/farmer/requirements/")

    requirements_qs = BuyerCropRequirement.objects.filter(
        status__in=["Open", "Matched"]
    ).select_related("buyer").prefetch_related("responses")

    # Search query
    q = request.GET.get("q", "").strip()
    if q:
        requirements_qs = requirements_qs.filter(
            Q(crop_name__icontains=q) |
            Q(quality_grade__icontains=q) |
            Q(village_or_town__icontains=q) |
            Q(district__icontains=q) |
            Q(buyer__business_name__icontains=q)
        )

    # State filter
    state_filter = request.GET.get("state", "").strip()
    if state_filter:
        requirements_qs = requirements_qs.filter(state__iexact=state_filter)

    # District filter
    district_filter = request.GET.get("district", "").strip()
    if district_filter:
        requirements_qs = requirements_qs.filter(district__iexact=district_filter)

    # Max price filter (Filter requirements whose stated budget is at least this price)
    min_price = request.GET.get("min_price", "").strip()
    if min_price:
        try:
            requirements_qs = requirements_qs.filter(max_price_per_unit__gte=Decimal(min_price))
        except (InvalidOperation, ValueError):
            pass

    # Min quantity filter
    min_quantity = request.GET.get("min_quantity", "").strip()
    if min_quantity:
        try:
            requirements_qs = requirements_qs.filter(quantity__gte=Decimal(min_quantity))
        except (InvalidOperation, ValueError):
            pass

    # Sorting
    sort_by = request.GET.get("sort_by", "latest")
    if sort_by == "price_desc":
        requirements_qs = requirements_qs.order_by("-max_price_per_unit")
    elif sort_by == "price_asc":
        requirements_qs = requirements_qs.order_by("max_price_per_unit")
    elif sort_by == "quantity_desc":
        requirements_qs = requirements_qs.order_by("-quantity")
    else:  # latest
        requirements_qs = requirements_qs.order_by("-created_at")

    requirements_list = list(requirements_qs)

    # Attach distances and existing response status for current farmer
    farmer_coords = (float(farmer.latitude), float(farmer.longitude)) if farmer.has_location else None

    # Get set of requirement IDs this farmer has already responded to
    farmer_responses_map = {
        r.requirement_id: r.status
        for r in FarmerSupplyResponse.objects.filter(farmer=farmer)
    }

    for req in requirements_list:
        req.user_distance_km = None
        req_coords = req.effective_coordinates
        if farmer_coords and req_coords:
            req.user_distance_km = geocoding_service.haversine_distance(
                farmer_coords[0], farmer_coords[1], req_coords[0], req_coords[1]
            )
        req.farmer_response_status = farmer_responses_map.get(req.id)
        req.farmer_has_responded = bool(req.farmer_response_status)

    if sort_by == "distance" and farmer_coords:
        requirements_list.sort(key=lambda x: (x.user_distance_km is None, x.user_distance_km or 999999))

    available_states = list(BuyerCropRequirement.objects.values_list("state", flat=True).distinct())
    available_districts = list(BuyerCropRequirement.objects.values_list("district", flat=True).distinct())

    return render(request, "farmers/farmer_buyer_requirements.html", {
        "farmer": farmer,
        "requirements": requirements_list,
        "requirements_count": len(requirements_list),
        "q": q,
        "selected_state": state_filter,
        "selected_district": district_filter,
        "min_price": min_price,
        "min_quantity": min_quantity,
        "sort_by": sort_by,
        "available_states": sorted([s for s in available_states if s]),
        "available_districts": sorted([d for d in available_districts if d]),
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def farmer_requirement_detail(request, requirement_id):
    """
    Detailed view of a buyer crop requirement for an authenticated farmer.
    Displays crop requirements, quality, delivery/pickup location, stated budget,
    and supply response form (or existing response status with withdraw option).
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect(f"/login/?next=/marketplace/farmer/requirement/{requirement_id}/")

    requirement = get_object_or_404(
        BuyerCropRequirement.objects.select_related("buyer"),
        id=requirement_id
    )

    # Check for existing response from this farmer
    existing_response = FarmerSupplyResponse.objects.filter(
        requirement=requirement,
        farmer=farmer
    ).first()

    # Calculate distance
    req_coords = requirement.effective_coordinates
    user_distance_km = None
    if farmer.has_location and req_coords:
        user_distance_km = geocoding_service.haversine_distance(
            float(farmer.latitude), float(farmer.longitude),
            req_coords[0], req_coords[1]
        )

    # Privacy check: precise business address & contact revealed only if response is accepted
    is_authorized_for_precise = bool(
        existing_response and existing_response.status == "Accepted"
    )

    # Generalized coordinates for map if unauthorized
    display_coords = req_coords
    if req_coords and not is_authorized_for_precise:
        display_coords = (round(req_coords[0], 2), round(req_coords[1], 2))

    return render(request, "farmers/farmer_requirement_detail.html", {
        "farmer": farmer,
        "requirement": requirement,
        "existing_response": existing_response,
        "user_distance_km": user_distance_km,
        "display_coords": display_coords,
        "is_authorized_for_precise": is_authorized_for_precise,
        "selected_languages": selected_languages,
        "active_language": active_language,
    })


def farmer_submit_response(request, requirement_id):
    """
    Allows an authenticated farmer to submit a supply response to an open buyer requirement.
    Validates positive quantity and price, and prevents duplicate active responses.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    if request.method != "POST":
        return redirect("farmer_requirement_detail", requirement_id=requirement_id)

    requirement = get_object_or_404(BuyerCropRequirement, id=requirement_id)

    if requirement.status not in ["Open", "Matched"]:
        return render(request, "farmers/farmer_requirement_detail.html", {
            "farmer": farmer,
            "requirement": requirement,
            "error": "ఈ అవసరం ప్రస్తుతం కొత్త స్పందనలను స్వీకరించడం లేదు (ముగిసింది లేదా పూర్తయింది) / This requirement is no longer accepting responses.",
        })

    # Duplicate active response check
    existing_active = FarmerSupplyResponse.objects.filter(
        requirement=requirement,
        farmer=farmer,
        status__in=["Pending", "Accepted"]
    ).first()

    if existing_active:
        return redirect("farmer_requirement_detail", requirement_id=requirement_id)

    quantity_str = request.POST.get("quantity", "").strip()
    price_str = request.POST.get("offered_price_per_unit", "").strip()
    quality_details = request.POST.get("quality_details", "").strip()
    message = request.POST.get("message", "").strip()

    error = None
    quantity = None
    try:
        quantity = Decimal(quantity_str)
        if quantity <= 0:
            error = "సరఫరా పరిమాణం 0 కంటే ఎక్కువగా ఉండాలి / Supply quantity must be greater than 0."
    except (InvalidOperation, ValueError, TypeError):
        error = "దయచేసి సరైన సంఖ్యలో పరిమాణం నమోదు చేయండి / Please enter a valid decimal number for quantity."

    offered_price = None
    if not error:
        try:
            offered_price = Decimal(price_str)
            if offered_price <= 0:
                error = "మీ ఆఫర్ ధర 0 కంటే ఎక్కువగా ఉండాలి / Offered price must be greater than 0."
        except (InvalidOperation, ValueError, TypeError):
            error = "దయచేసి సరైన సంఖ్యలో ధర నమోదు చేయండి / Please enter a valid decimal number for price."

    if error:
        return render(request, "farmers/farmer_requirement_detail.html", {
            "farmer": farmer,
            "requirement": requirement,
            "error": error,
            "form_quantity": quantity_str,
            "form_price": price_str,
            "form_quality": quality_details,
            "form_message": message,
        })

    # If farmer previously had a Withdrawn/Rejected response, we can update or create a new response
    past_response = FarmerSupplyResponse.objects.filter(
        requirement=requirement,
        farmer=farmer,
        status__in=["Withdrawn", "Rejected"]
    ).first()

    if past_response:
        past_response.quantity = quantity
        past_response.offered_price_per_unit = offered_price
        past_response.quality_details = quality_details or None
        past_response.message = message or None
        past_response.status = "Pending"
        past_response.save()
    else:
        FarmerSupplyResponse.objects.create(
            requirement=requirement,
            farmer=farmer,
            quantity=quantity,
            offered_price_per_unit=offered_price,
            quality_details=quality_details or None,
            message=message or None,
            status="Pending"
        )

    return redirect("farmer_requirement_detail", requirement_id=requirement_id)


def farmer_withdraw_response(request, response_id):
    """
    Allows a farmer to withdraw their pending supply response.
    """
    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("login_farmer")

    if request.method != "POST":
        return redirect("farmer_my_responses")

    response = get_object_or_404(
        FarmerSupplyResponse.objects.select_related("requirement"),
        id=response_id,
        farmer=farmer
    )

    if response.status == "Pending":
        response.status = "Withdrawn"
        response.save()

    return redirect("farmer_requirement_detail", requirement_id=response.requirement_id)


def farmer_my_responses(request):
    """
    Dashboard for authenticated farmers to view and manage all their submitted responses
    to buyer crop requirements, tracking their acceptance, pending status, and buyer contact details.
    """
    selected_languages = request.session.get("selected_languages", ["Telugu", "English"])
    active_language = request.session.get("active_language", "Telugu")

    farmer = get_authenticated_farmer(request)
    if not farmer:
        return redirect("/login/?next=/marketplace/farmer/my-responses/")

    responses = FarmerSupplyResponse.objects.filter(
        farmer=farmer
    ).select_related("requirement__buyer").order_by("-created_at")

    return render(request, "farmers/farmer_my_responses.html", {
        "farmer": farmer,
        "responses": responses,
        "responses_count": responses.count(),
        "selected_languages": selected_languages,
        "active_language": active_language,
    })
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.contrib.admin.views.decorators import staff_member_required


@staff_member_required
@require_GET
def database_check(request):
    try:
        connection.ensure_connection()

        return JsonResponse({
            "database": connection.vendor,
            "connected": connection.is_usable()
        })

    except Exception:
        return JsonResponse({
            "connected": False,
            "message": "Database connection failed"
        }, status=503)


