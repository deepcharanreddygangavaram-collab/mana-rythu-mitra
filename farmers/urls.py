from django.urls import path
from . import views
from rentals import views as rental_views

urlpatterns = [
    # Farmer Auth & Portal
    path("", views.select_language, name="select_language"),
    path("select-language/", views.select_language, name="select_language_explicit"),
    path("select-role/", views.select_role, name="select_role"),
    path("options/", views.auth_options, name="auth_options"),
    path("register/", views.register_farmer, name="register_farmer"),
    path("login/", views.login_farmer, name="login_farmer"),
    path("verify-otp/", views.verify_otp, name="verify_otp"),
    path("resend-otp/", views.resend_otp, name="resend_otp"),
    path("logout/", views.logout_farmer, name="logout_farmer"),
    path("dashboard/", views.farmer_dashboard, name="farmer_dashboard"),
    path("dashboard/weather-alerts/", views.farmer_weather_alerts, name="farmer_weather_alerts"),
    path("dashboard/rental-service/", rental_views.farmer_rental_search, name="farmer_rental_service"),
    path("dashboard/rental-service/save-location/", rental_views.farmer_rental_save_location, name="farmer_rental_save_location"),
    path("dashboard/rental-service/book/<int:equipment_id>/", rental_views.farmer_book_equipment, name="farmer_book_equipment"),
    path("dashboard/rental-service/bookings/", rental_views.farmer_rental_bookings, name="farmer_rental_bookings"),
    path("dashboard/rental-service/bookings/<int:booking_id>/cancel/", rental_views.farmer_cancel_booking, name="farmer_cancel_booking"),
    path("dashboard/rental-service/bookings/<int:booking_id>/review/", rental_views.farmer_submit_review, name="farmer_submit_review"),
    path("profile/", views.farmer_profile, name="farmer_profile"),
    path("success/", views.registration_success, name="registration_success"),
    path("schemes/", views.schemes_list, name="schemes_list"),

    # Renter routes are now mounted via the dedicated `rentals` app under /renter/

    # Location & Geocoding APIs (Instamart Map Support)
    path("api/reverse-geocode/", views.api_reverse_geocode, name="api_reverse_geocode"),
    path("api/search-location/", views.api_search_location, name="api_search_location"),

    # Farmer Crops
    path("crops/add/", views.add_farmer_crop, name="add_farmer_crop"),
    path("crops/", views.farmer_crops_list, name="farmer_crops_list"),

    # Crop Disease Detection
    path("disease-detection/", views.crop_disease_detection, name="crop_disease_detection"),
    path("disease-detection/report/<int:report_id>/", views.crop_disease_report_detail, name="crop_disease_report_detail"),
    path("disease-detection/history/", views.crop_disease_reports_history, name="crop_disease_reports_history"),

    # Buyer Authentication & Accounts (Phase 2)
    path("marketplace/buyer/register/", views.buyer_register, name="buyer_register"),
    path("marketplace/buyer/profile/", views.buyer_profile, name="buyer_profile"),
    path("marketplace/buyer/request-otp/", views.buyer_request_otp, name="buyer_request_otp"),
    path("marketplace/buyer/verify-otp/", views.buyer_verify_otp, name="buyer_verify_otp"),
    path("marketplace/buyer/login/", views.buyer_login, name="buyer_login"),
    path("marketplace/buyer/logout/", views.buyer_logout, name="buyer_logout"),
    path("marketplace/buyer/offers/", views.buyer_my_offers, name="buyer_my_offers"),
    path("marketplace/buyer/offer/<int:offer_id>/withdraw/", views.buyer_withdraw_offer, name="buyer_withdraw_offer"),


    # Farmer Marketplace: Sell Crop & My Listings (Phase 3)
    path("marketplace/farmer/sell/", views.sell_crop, name="sell_crop"),
    path("marketplace/farmer/listings/", views.farmer_my_listings, name="farmer_my_listings"),
    path("marketplace/farmer/listing/<int:listing_id>/close/", views.close_crop_listing, name="close_crop_listing"),

    # Buyer Marketplace: Browse & Submit Offers (Phase 4)
    path("marketplace/", views.marketplace_browse, name="marketplace_browse"),
    path("marketplace/browse/", views.marketplace_browse, name="marketplace_browse_explicit"),
    path("marketplace/listing/<int:listing_id>/", views.marketplace_listing_detail, name="marketplace_listing_detail"),
    path("marketplace/listing/<int:listing_id>/offer/", views.submit_buyer_offer, name="submit_buyer_offer"),

    # Farmer Marketplace: Find Buyers at Best Price & Accept/Reject (Phase 5)
    path("marketplace/farmer/best-offers/", views.farmer_best_offers_dashboard, name="farmer_best_offers_dashboard"),
    path("marketplace/farmer/offer/<int:offer_id>/accept/", views.farmer_accept_offer, name="farmer_accept_offer"),
    path("marketplace/farmer/offer/<int:offer_id>/reject/", views.farmer_reject_offer, name="farmer_reject_offer"),

    # Buyer Crop Requirements & Farmer Supply Responses (Phase 6)
    path("marketplace/buyer/requirements/post/", views.buyer_post_requirement, name="buyer_post_requirement"),
    path("marketplace/buyer/requirements/", views.buyer_my_requirements, name="buyer_my_requirements"),
    path("marketplace/buyer/requirement/<int:requirement_id>/close/", views.buyer_close_requirement, name="buyer_close_requirement"),
    path("marketplace/buyer/requirement/<int:requirement_id>/responses/", views.buyer_requirement_responses, name="buyer_requirement_responses"),
    path("marketplace/buyer/response/<int:response_id>/accept/", views.buyer_accept_response, name="buyer_accept_response"),
    path("marketplace/buyer/response/<int:response_id>/reject/", views.buyer_reject_response, name="buyer_reject_response"),

    path("marketplace/farmer/requirements/", views.farmer_buyer_requirements, name="farmer_buyer_requirements"),
    path("marketplace/farmer/requirement/<int:requirement_id>/", views.farmer_requirement_detail, name="farmer_requirement_detail"),
    path("marketplace/farmer/requirement/<int:requirement_id>/respond/", views.farmer_submit_response, name="farmer_submit_response"),
    path("marketplace/farmer/response/<int:response_id>/withdraw/", views.farmer_withdraw_response, name="farmer_withdraw_response"),
    path("marketplace/farmer/my-responses/", views.farmer_my_responses, name="farmer_my_responses")
    ]


