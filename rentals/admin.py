from django.contrib import admin

from .models import BlockedSlot, Equipment, EquipmentReview, RentalBooking, Renter


@admin.register(Renter)
class RenterAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "mobile",
        "village",
        "district",
        "state",
        "service_radius_km",
        "approval_status",
        "created_at",
    )
    list_filter = ("approval_status", "state", "district", "preferred_language", "created_at")
    search_fields = ("name", "mobile", "village", "district", "state")
    actions = ("approve_renters", "reject_renters")
    readonly_fields = ("created_at", "updated_at")

    @admin.action(description="Approve selected renter accounts")
    def approve_renters(self, request, queryset):
        updated = queryset.update(approval_status="approved")
        self.message_user(request, f"Approved {updated} renter account(s).")

    @admin.action(description="Reject selected renter accounts")
    def reject_renters(self, request, queryset):
        updated = queryset.update(approval_status="rejected")
        self.message_user(request, f"Rejected {updated} renter account(s).")


@admin.register(Equipment)
class EquipmentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "name",
        "category",
        "renter",
        "price_unit",
        "rental_rate",
        "minimum_charge",
        "is_active",
        "created_at",
    )
    list_filter = ("category", "price_unit", "is_active", "operator_included", "fuel_included", "created_at")
    search_fields = ("name", "renter__name", "renter__mobile", "renter__village", "renter__district")
    readonly_fields = ("created_at", "updated_at")


@admin.register(BlockedSlot)
class BlockedSlotAdmin(admin.ModelAdmin):
    list_display = ("id", "equipment", "date", "slot", "created_at")
    list_filter = ("slot", "date", "created_at")
    search_fields = ("equipment__name", "equipment__renter__name", "equipment__renter__mobile")
    readonly_fields = ("created_at",)


@admin.register(RentalBooking)
class RentalBookingAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "equipment",
        "farmer",
        "date",
        "slot",
        "acres",
        "quoted_total",
        "status",
        "created_at",
    )
    list_filter = ("status", "slot", "date", "work_type", "created_at")
    search_fields = (
        "equipment__name",
        "equipment__renter__name",
        "farmer__name",
        "farmer__mobile",
        "farm_location",
    )
    readonly_fields = ("created_at", "updated_at")


@admin.register(EquipmentReview)
class EquipmentReviewAdmin(admin.ModelAdmin):
    list_display = ("id", "equipment", "farmer", "booking", "rating", "created_at")
    list_filter = ("rating", "created_at")
    search_fields = ("equipment__name", "farmer__name", "feedback")
    readonly_fields = ("created_at",)


