"""
Database models for the Mana Rythu Mitra Farm Equipment Rental module (Phase 2).

Includes:
- Renter: Equipment owner account (admin-approved; owners cannot self-approve).
- Equipment: Agricultural machinery registered by a Renter.
- BlockedSlot: Owner-blocked date + time slot preventing farmer booking requests.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class Renter(models.Model):
    APPROVAL_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    name = models.CharField(max_length=100)
    mobile = models.CharField(max_length=10, unique=True)
    village = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    service_radius_km = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("15.00"),
        validators=[MinValueValidator(Decimal("1.00"))],
    )
    preferred_language = models.CharField(max_length=30, default="Telugu")
    approval_status = models.CharField(
        max_length=20,
        choices=APPROVAL_STATUS_CHOICES,
        default="pending",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_location(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def is_approved(self) -> bool:
        return self.approval_status == "approved"

    @property
    def general_location(self) -> str:
        parts = [p for p in [self.village, self.district, self.state] if p]
        return ", ".join(parts) if parts else "Location not specified"

    @property
    def coordinates_display(self) -> str:
        if self.has_location:
            return f"{round(self.latitude, 4)}, {round(self.longitude, 4)}"
        return ""

    def __str__(self) -> str:
        return f"{self.name} ({self.village}, {self.district}) [{self.approval_status}]"


class Equipment(models.Model):
    CATEGORY_CHOICES = [
        ("tractor", "Tractor"),
        ("rotavator", "Rotavator"),
        ("cultivator", "Cultivator"),
        ("seed_drill", "Seed drill"),
        ("harvester", "Harvester"),
        ("paddy_transplanter", "Paddy transplanter"),
        ("sprayer", "Sprayer"),
        ("thresher", "Thresher"),
        ("other", "Other agricultural equipment"),
    ]

    PRICE_UNIT_CHOICES = [
        ("per_acre", "Per acre"),
        ("per_hour", "Per hour"),
    ]

    renter = models.ForeignKey(
        Renter,
        on_delete=models.CASCADE,
        related_name="equipment",
    )
    category = models.CharField(max_length=40, choices=CATEGORY_CHOICES)
    name = models.CharField(max_length=150)
    horsepower = models.PositiveIntegerField(null=True, blank=True)
    photo = models.FileField(upload_to="equipment_photos/", null=True, blank=True)

    price_unit = models.CharField(
        max_length=20,
        choices=PRICE_UNIT_CHOICES,
        default="per_acre",
    )
    rental_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    hours_per_acre = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    minimum_charge = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    free_travel_km = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    additional_rate_per_km = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    operator_included = models.BooleanField(default=True)
    operator_charge_per_job = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    fuel_included = models.BooleanField(default=True)
    fuel_charge_per_acre = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "Equipment"

    def clean(self):
        super().clean()
        if self.price_unit == "per_hour" and (self.hours_per_acre is None or self.hours_per_acre <= 0):
            raise ValidationError({"hours_per_acre": "Hours required per acre must be greater than 0 for per-hour pricing."})
        if self.operator_included:
            self.operator_charge_per_job = Decimal("0.00")
        if self.fuel_included:
            self.fuel_charge_per_acre = Decimal("0.00")

    def has_active_bookings(self) -> bool:
        """
        Hook for Phase 4 booking integrity: returns True when accepted or in-progress
        bookings exist for this equipment, preventing edits that would invalidate them.
        """
        bookings_rel = getattr(self, "bookings", None)
        if bookings_rel is None:
            return False
        return bookings_rel.filter(status__in=("accepted", "in_progress")).exists()

    def __str__(self) -> str:
        return f"{self.name} ({self.get_category_display()}) - {self.renter.name}"


class BlockedSlot(models.Model):
    SLOT_CHOICES = [
        ("morning", "Morning"),
        ("afternoon", "Afternoon"),
    ]

    equipment = models.ForeignKey(
        Equipment,
        on_delete=models.CASCADE,
        related_name="blocked_slots",
    )
    date = models.DateField()
    slot = models.CharField(max_length=20, choices=SLOT_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "slot"]
        constraints = [
            models.UniqueConstraint(
                fields=["equipment", "date", "slot"],
                name="unique_blocked_equipment_date_slot",
            )
        ]

    def __str__(self) -> str:
        return f"{self.equipment.name} - {self.date} ({self.get_slot_display()})"


class RentalBooking(models.Model):
    STATUS_CHOICES = [
        ("requested", "Requested"),
        ("accepted", "Accepted"),
        ("in_progress", "In progress"),
        ("completed", "Completed"),
        ("declined", "Declined"),
        ("cancelled", "Cancelled"),
    ]

    OWNER_TRANSITIONS = {
        "requested": {"accepted", "declined"},
        "accepted": {"in_progress"},
        "in_progress": {"completed"},
    }

    FARMER_TRANSITIONS = {
        "requested": {"cancelled"},
        "accepted": {"cancelled"},
    }

    CONTACT_VISIBLE_STATUSES = ("accepted", "in_progress", "completed")

    farmer = models.ForeignKey(
        "farmers.Farmer",
        on_delete=models.CASCADE,
        related_name="rental_bookings",
    )
    equipment = models.ForeignKey(
        Equipment,
        on_delete=models.CASCADE,
        related_name="bookings",
    )
    work_type = models.CharField(max_length=40, choices=Equipment.CATEGORY_CHOICES)
    acres = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    date = models.DateField()
    slot = models.CharField(max_length=20, choices=BlockedSlot.SLOT_CHOICES)

    farm_location = models.CharField(max_length=255)
    farm_address = models.TextField(blank=True, default="")
    farm_latitude = models.DecimalField(max_digits=9, decimal_places=6)
    farm_longitude = models.DecimalField(max_digits=9, decimal_places=6)
    distance_km = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
    )

    quoted_total = models.DecimalField(max_digits=10, decimal_places=2)
    price_breakdown = models.JSONField(default=dict)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="requested",
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["equipment", "date", "slot"],
                condition=Q(status="accepted"),
                name="unique_accepted_booking_equipment_date_slot",
            )
        ]

    @property
    def contacts_revealed(self) -> bool:
        """Exact contact numbers and farm coordinates/address are visible only after acceptance."""
        return self.status in self.CONTACT_VISIBLE_STATUSES

    @property
    def can_farmer_cancel(self) -> bool:
        return "cancelled" in self.FARMER_TRANSITIONS.get(self.status, set())

    def can_owner_transition_to(self, target_status: str) -> bool:
        return target_status in self.OWNER_TRANSITIONS.get(self.status, set())

    def __str__(self) -> str:
        return f"Booking #{self.id}: {self.equipment.name} on {self.date} ({self.slot}) [{self.status}]"


class EquipmentReview(models.Model):
    booking = models.OneToOneField(
        RentalBooking,
        on_delete=models.CASCADE,
        related_name="review",
    )
    farmer = models.ForeignKey(
        "farmers.Farmer",
        on_delete=models.CASCADE,
        related_name="equipment_reviews",
    )
    equipment = models.ForeignKey(
        Equipment,
        on_delete=models.CASCADE,
        related_name="reviews",
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    feedback = models.TextField(blank=True, default="", max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(rating__gte=1) & Q(rating__lte=5),
                name="review_rating_between_1_and_5",
            )
        ]

    def clean(self):
        super().clean()
        if self.booking_id:
            if self.booking.status != "completed":
                raise ValidationError("Reviews can only be submitted for completed bookings.")
            if self.farmer_id and self.farmer_id != self.booking.farmer_id:
                raise ValidationError("Only the farmer who made the booking can submit a review.")
            if self.equipment_id and self.equipment_id != self.booking.equipment_id:
                raise ValidationError("Review equipment must match the booked equipment.")

    def __str__(self) -> str:
        return f"Review #{self.id}: {self.equipment.name} ({self.rating}/5) by {self.farmer.name}"


