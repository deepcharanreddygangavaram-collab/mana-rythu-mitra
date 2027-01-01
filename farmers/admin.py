

# Register your models here.

from django.contrib import admin
from .models import (
    Farmer, Scheme, FarmerCrop, CropDiseaseReport, Buyer, CropListing, BuyerOffer,
    BuyerCropRequirement, FarmerSupplyResponse, OTPRecord
)


@admin.register(Farmer)
class FarmerAdmin(admin.ModelAdmin):
    list_display = ("name", "mobile", "state", "district", "town", "village", "total_land_acres")
    search_fields = ("name", "mobile", "district", "town", "village")


@admin.register(Scheme)
class SchemeAdmin(admin.ModelAdmin):
    list_display = ("name", "government", "department", "deadline", "is_active")
    list_filter = ("government", "is_active", "department")
    search_fields = ("name", "department")


@admin.register(FarmerCrop)
class FarmerCropAdmin(admin.ModelAdmin):
    list_display = ("crop_name", "farmer", "land_area", "area_unit", "sowing_date", "created_date")
    list_filter = ("area_unit", "created_date")
    search_fields = ("crop_name", "farmer__name", "farmer__mobile")


@admin.register(CropDiseaseReport)
class CropDiseaseReportAdmin(admin.ModelAdmin):
    list_display = ("id", "farmer", "crop", "status", "predicted_disease", "confidence_score", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("farmer__name", "farmer__mobile", "predicted_disease", "crop__crop_name")


@admin.register(Buyer)
class BuyerAdmin(admin.ModelAdmin):
    list_display = ("business_name", "contact_name", "mobile", "business_type", "state", "district", "status", "created_at")
    list_filter = ("business_type", "status", "state", "created_at")
    search_fields = ("business_name", "contact_name", "mobile", "district", "village_or_town")


@admin.register(CropListing)
class CropListingAdmin(admin.ModelAdmin):
    list_display = ("id", "crop_name", "farmer", "quantity", "quantity_unit", "expected_price_per_unit", "status", "market_location", "created_at")
    list_filter = ("status", "quantity_unit", "created_at")
    search_fields = ("crop_name", "farmer__name", "farmer__mobile", "market_location", "district")


@admin.register(BuyerOffer)
class BuyerOfferAdmin(admin.ModelAdmin):
    list_display = ("id", "buyer", "crop_listing", "offered_price_per_unit", "quantity_requested", "total_offer_value", "status", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("buyer__business_name", "buyer__contact_name", "crop_listing__crop_name")


@admin.register(BuyerCropRequirement)
class BuyerCropRequirementAdmin(admin.ModelAdmin):
    list_display = ("id", "crop_name", "buyer", "quantity", "quantity_unit", "max_price_per_unit", "status", "preferred_date", "created_at")
    list_filter = ("status", "quantity_unit", "created_at")
    search_fields = ("crop_name", "buyer__business_name", "buyer__contact_name", "district", "village_or_town")


@admin.register(FarmerSupplyResponse)
class FarmerSupplyResponseAdmin(admin.ModelAdmin):
    list_display = ("id", "farmer", "requirement", "quantity", "offered_price_per_unit", "total_value", "status", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("farmer__name", "farmer__mobile", "requirement__crop_name", "requirement__buyer__business_name")


@admin.register(OTPRecord)
class OTPRecordAdmin(admin.ModelAdmin):
    list_display = ("id", "masked_mobile", "purpose", "delivery_status", "attempts", "max_attempts", "is_used", "is_invalidated", "expires_at", "created_at")
    list_filter = ("purpose", "delivery_status", "is_used", "is_invalidated", "created_at")
    search_fields = ("mobile",)
    exclude = ("otp_hash", "salt")
    readonly_fields = ("mobile", "purpose", "delivery_status", "attempts", "max_attempts", "is_used", "is_invalidated", "expires_at", "created_at")

    @admin.display(description="Mobile")
    def masked_mobile(self, obj):
        return f"******{obj.mobile[-4:]}" if len(obj.mobile) >= 4 else "****"

    def has_add_permission(self, request):
        return False




