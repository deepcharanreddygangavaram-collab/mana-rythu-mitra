from django.urls import path

from . import views

urlpatterns = [
    # Renter Authentication (Phase 2 — reuses Phase 1 otp_service & sms_service)
    path("register/", views.renter_register, name="renter_register"),
    path("login/", views.renter_login, name="renter_login"),
    path("verify-otp/", views.renter_verify_otp, name="renter_verify_otp"),
    path("resend-otp/", views.renter_resend_otp, name="renter_resend_otp"),
    path("logout/", views.renter_logout, name="renter_logout"),

    # Renter / Owner Dashboard & Equipment Management (Phase 2)
    path("dashboard/", views.renter_dashboard, name="renter_dashboard"),
    path("equipment/", views.renter_equipment_list, name="renter_equipment_list"),
    path("equipment/add/", views.renter_equipment_add, name="renter_equipment_add"),
    path("equipment/<int:equipment_id>/edit/", views.renter_equipment_edit, name="renter_equipment_edit"),
    path("equipment/<int:equipment_id>/toggle/", views.renter_equipment_toggle, name="renter_equipment_toggle"),
    path("equipment/<int:equipment_id>/availability/", views.renter_equipment_availability, name="renter_equipment_availability"),
    path("equipment/<int:equipment_id>/availability/<int:slot_id>/unblock/", views.renter_unblock_slot, name="renter_unblock_slot"),

    # Owner Booking Management (Phase 4)
    path("bookings/", views.renter_bookings, name="renter_bookings"),
    path("bookings/<int:booking_id>/status/<str:new_status>/", views.renter_update_booking_status, name="renter_update_booking_status"),
]
