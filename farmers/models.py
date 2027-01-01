from django.db import models


class Farmer(models.Model):
    name = models.CharField(max_length=100)
    mobile = models.CharField(max_length=10, unique=True)
    state = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    village = models.CharField(max_length=100)
    town = models.CharField(max_length=100, blank=True, default="")
    total_land_acres = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    languages = models.CharField(max_length=250, default="Telugu", blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    address = models.TextField(blank=True, null=True)
    pincode = models.CharField(max_length=10, blank=True, null=True)

    @property
    def has_location(self):
        return bool(self.latitude is not None and self.longitude is not None)

    @property
    def general_location(self):
        parts = [p for p in [self.village, self.town, self.district, self.state] if p]
        return ", ".join(parts) if parts else "Location not specified"

    @property
    def coordinates_display(self):
        if self.has_location:
            return f"{round(self.latitude, 4)}, {round(self.longitude, 4)}"
        return ""

    def __str__(self):
        return self.name


class Scheme(models.Model):
    GOVERNMENT_CHOICES = [
        ("CENTRAL", "Central Government"),
        ("ANDHRA_PRADESH", "Andhra Pradesh Government"),
    ]

    name = models.CharField(max_length=200)
    government = models.CharField(
        max_length=20,
        choices=GOVERNMENT_CHOICES
    )
    department = models.CharField(max_length=200)
    benefits = models.TextField()
    eligibility = models.TextField()
    required_documents = models.TextField()
    application_process = models.TextField()
    official_website = models.URLField()
    deadline = models.DateField(null=True, blank=True)
    last_verified = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class FarmerCrop(models.Model):
    AREA_UNIT_CHOICES = [
        ("Acres", "Acres"),
        ("Hectares", "Hectares"),
    ]

    farmer = models.ForeignKey(
        Farmer,
        on_delete=models.CASCADE,
        related_name="crops"
    )
    crop_name = models.CharField(max_length=100)
    land_area = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        null=True,
        blank=True
    )
    area_unit = models.CharField(
        max_length=20,
        choices=AREA_UNIT_CHOICES,
        default="Acres"
    )
    sowing_date = models.DateField(null=True, blank=True)
    created_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_date"]

    def __str__(self):
        return f"{self.farmer.name} - {self.crop_name}"


class CropDiseaseReport(models.Model):
    STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Completed", "Completed"),
        ("Failed", "Failed"),
    ]

    farmer = models.ForeignKey(
        Farmer,
        on_delete=models.CASCADE,
        related_name="disease_reports"
    )
    crop = models.ForeignKey(
        FarmerCrop,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disease_reports"
    )
    image = models.FileField(upload_to="crop_disease_images/")
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Pending"
    )
    predicted_disease = models.CharField(
        max_length=200,
        blank=True,
        null=True
    )
    confidence_score = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    explanation = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        crop_title = self.crop.crop_name if self.crop else "General Crop"
        return f"Report #{self.id} - {self.farmer.name} ({crop_title}) [{self.status}]"


class Buyer(models.Model):
    BUSINESS_TYPE_CHOICES = [
        ("wholesaler", "Wholesaler (టోకు వ్యాపారి)"),
        ("retailer", "Retailer (చిల్లర వ్యాపారి)"),
        ("processor", "Food Processor / Mill (ఆహార ప్రాసెసింగ్ / మిల్లు)"),
        ("exporter", "Exporter (ఎగుమతిదారు)"),
        ("individual", "Individual / Bulk Buyer (వ్యక్తిగత కొనుగోలుదారు)"),
        ("other", "Other (ఇతరులు)"),
    ]
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Suspended", "Suspended"),
    ]

    business_name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=10, unique=True)
    password = models.CharField(max_length=128)  # Hashed password via make_password
    business_type = models.CharField(
        max_length=30,
        choices=BUSINESS_TYPE_CHOICES,
        default="wholesaler"
    )
    state = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    village_or_town = models.CharField(max_length=100)
    business_address = models.TextField(blank=True, null=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pincode = models.CharField(max_length=10, blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Active"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_location(self):
        return bool(self.latitude is not None and self.longitude is not None)

    @property
    def general_location(self):
        parts = [p for p in [self.village_or_town, self.district, self.state] if p]
        return ", ".join(parts) if parts else "Location not specified"

    @property
    def coordinates_display(self):
        if self.has_location:
            return f"{round(self.latitude, 4)}, {round(self.longitude, 4)}"
        return ""

    def set_password(self, raw_password):
        from django.contrib.auth.hashers import make_password
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        from django.contrib.auth.hashers import check_password
        return check_password(raw_password, self.password)

    def __str__(self):
        return f"{self.business_name} ({self.contact_name} - {self.mobile})"


class CropListing(models.Model):
    QUANTITY_UNIT_CHOICES = [
        ("kg", "Kilograms (kg)"),
        ("quintal", "Quintals (100 kg)"),
        ("tonne", "Tonnes (1000 kg)"),
    ]
    STATUS_CHOICES = [
        ("Active", "Active"),
        ("Negotiating", "Negotiating"),
        ("Sold", "Sold"),
        ("Closed", "Closed"),
    ]

    farmer = models.ForeignKey(
        Farmer,
        on_delete=models.CASCADE,
        related_name="crop_listings"
    )
    farmer_crop = models.ForeignKey(
        FarmerCrop,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="listings"
    )
    crop_name = models.CharField(max_length=100)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    quantity_unit = models.CharField(
        max_length=20,
        choices=QUANTITY_UNIT_CHOICES,
        default="quintal"
    )
    expected_price_per_unit = models.DecimalField(max_digits=10, decimal_places=2)
    quality_grade = models.CharField(max_length=50, blank=True, null=True)
    harvest_date = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    market_location = models.CharField(max_length=150)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pickup_address = models.TextField(blank=True, null=True)
    pincode = models.CharField(max_length=10, blank=True, null=True)
    use_farmer_location = models.BooleanField(default=False)
    crop_photo = models.FileField(upload_to="crop_listings/", blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Active"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_location(self):
        if self.latitude is not None and self.longitude is not None:
            return True
        if self.use_farmer_location and self.farmer and self.farmer.has_location:
            return True
        return False

    @property
    def effective_coordinates(self):
        if self.latitude is not None and self.longitude is not None:
            return (float(self.latitude), float(self.longitude))
        if self.use_farmer_location and self.farmer and self.farmer.has_location:
            return (float(self.farmer.latitude), float(self.farmer.longitude))
        return None

    @property
    def general_location(self):
        parts = [p for p in [self.market_location, self.district, self.state] if p]
        return ", ".join(parts) if parts else "Location not specified"

    @property
    def effective_address(self):
        if self.pickup_address:
            return self.pickup_address
        if self.use_farmer_location and self.farmer and self.farmer.address:
            return self.farmer.address
        return self.general_location

    @property
    def total_expected_value(self):
        return self.quantity * self.expected_price_per_unit

    @property
    def highest_offer(self):
        return self.offers.filter(status__in=["Pending", "Accepted"]).order_by("-offered_price_per_unit").first()

    @property
    def active_offers_count(self):
        return self.offers.filter(status="Pending").count()

    def __str__(self):
        return f"Listing #{self.id}: {self.crop_name} ({self.quantity} {self.quantity_unit}) - {self.farmer.name} [{self.status}]"


class BuyerOffer(models.Model):
    STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Accepted", "Accepted"),
        ("Rejected", "Rejected"),
        ("Withdrawn", "Withdrawn"),
    ]

    buyer = models.ForeignKey(
        Buyer,
        on_delete=models.CASCADE,
        related_name="offers"
    )
    crop_listing = models.ForeignKey(
        CropListing,
        on_delete=models.CASCADE,
        related_name="offers"
    )
    offered_price_per_unit = models.DecimalField(max_digits=10, decimal_places=2)
    quantity_requested = models.DecimalField(max_digits=10, decimal_places=2)
    message = models.TextField(blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Pending"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def total_offer_value(self):
        return self.offered_price_per_unit * self.quantity_requested

    def __str__(self):
        return f"Offer #{self.id}: {self.buyer.business_name} for Listing #{self.crop_listing_id} (₹{self.offered_price_per_unit}/{self.crop_listing.quantity_unit}) [{self.status}]"


class BuyerCropRequirement(models.Model):
    QUANTITY_UNIT_CHOICES = [
        ("kg", "Kilograms (kg)"),
        ("quintal", "Quintals (100 kg)"),
        ("tonne", "Tonnes (1000 kg)"),
    ]
    STATUS_CHOICES = [
        ("Open", "Open (తెరిచి ఉంది)"),
        ("Matched", "Matched (పాక్షికంగా కుదిరింది)"),
        ("Fulfilled", "Fulfilled (పూర్తయింది)"),
        ("Closed", "Closed (ముగిసింది)"),
    ]

    buyer = models.ForeignKey(
        Buyer,
        on_delete=models.CASCADE,
        related_name="crop_requirements"
    )
    crop_name = models.CharField(max_length=100)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    quantity_unit = models.CharField(
        max_length=20,
        choices=QUANTITY_UNIT_CHOICES,
        default="quintal"
    )
    max_price_per_unit = models.DecimalField(max_digits=10, decimal_places=2)
    quality_grade = models.CharField(max_length=100, blank=True, null=True)
    preferred_date = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    village_or_town = models.CharField(max_length=150)
    delivery_address = models.TextField(blank=True, null=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pincode = models.CharField(max_length=10, blank=True, null=True)
    use_buyer_location = models.BooleanField(default=True)
    additional_notes = models.TextField(blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Open"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_location(self):
        if self.latitude is not None and self.longitude is not None:
            return True
        if self.use_buyer_location and self.buyer and self.buyer.has_location:
            return True
        return False

    @property
    def effective_coordinates(self):
        if self.latitude is not None and self.longitude is not None:
            return (float(self.latitude), float(self.longitude))
        if self.use_buyer_location and self.buyer and self.buyer.has_location:
            return (float(self.buyer.latitude), float(self.buyer.longitude))
        return None

    @property
    def general_location(self):
        parts = [p for p in [self.village_or_town, self.district, self.state] if p]
        return ", ".join(parts) if parts else "Location not specified"

    @property
    def effective_address(self):
        if self.delivery_address:
            return self.delivery_address
        if self.use_buyer_location and self.buyer and self.buyer.business_address:
            return self.buyer.business_address
        return self.general_location

    @property
    def total_budget(self):
        return self.quantity * self.max_price_per_unit

    @property
    def active_responses_count(self):
        return self.responses.filter(status="Pending").count()

    @property
    def total_responses_count(self):
        return self.responses.count()

    @property
    def accepted_quantity(self):
        from django.db.models import Sum
        total = self.responses.filter(status="Accepted").aggregate(Sum("quantity"))["quantity__sum"]
        return total or 0

    @property
    def remaining_quantity(self):
        rem = self.quantity - self.accepted_quantity
        return rem if rem > 0 else 0

    @property
    def lowest_response_price(self):
        lowest = self.responses.filter(status__in=["Pending", "Accepted"]).order_by("offered_price_per_unit").first()
        return lowest.offered_price_per_unit if lowest else None

    def __str__(self):
        return f"Requirement #{self.id}: {self.buyer.business_name} needs {self.crop_name} ({self.quantity} {self.quantity_unit} @ max ₹{self.max_price_per_unit}) [{self.status}]"


class FarmerSupplyResponse(models.Model):
    STATUS_CHOICES = [
        ("Pending", "Pending (పరిశీలనలో ఉంది)"),
        ("Accepted", "Accepted (ఆమోదించబడింది)"),
        ("Rejected", "Rejected (తిరస్కరించబడింది)"),
        ("Withdrawn", "Withdrawn (ఉపసంహరించబడింది)"),
    ]

    requirement = models.ForeignKey(
        BuyerCropRequirement,
        on_delete=models.CASCADE,
        related_name="responses"
    )
    farmer = models.ForeignKey(
        Farmer,
        on_delete=models.CASCADE,
        related_name="supply_responses"
    )
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    offered_price_per_unit = models.DecimalField(max_digits=10, decimal_places=2)
    quality_details = models.CharField(max_length=200, blank=True, null=True)
    message = models.TextField(blank=True, null=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="Pending"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["offered_price_per_unit", "-created_at"]

    @property
    def total_value(self):
        return self.quantity * self.offered_price_per_unit

    def __str__(self):
        return f"Response #{self.id}: {self.farmer.name} for Requirement #{self.requirement_id} ({self.quantity} {self.requirement.quantity_unit} @ ₹{self.offered_price_per_unit}) [{self.status}]"


class OTPRecord(models.Model):
    PURPOSE_CHOICES = [
        ("farmer_login", "Farmer Login"),
        ("farmer_register", "Farmer Registration"),
        ("buyer_register", "Buyer Registration"),
        ("renter_login", "Renter Login"),
        ("renter_register", "Renter Registration"),
    ]
    DELIVERY_STATUS_CHOICES = [
        ("sent", "Sent"),
        ("dev", "Development Mode"),
        ("failed", "Failed"),
    ]

    mobile = models.CharField(max_length=10, db_index=True)
    purpose = models.CharField(max_length=30, choices=PURPOSE_CHOICES, db_index=True)
    otp_hash = models.CharField(max_length=128)
    salt = models.CharField(max_length=32)
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    is_used = models.BooleanField(default=False)
    is_invalidated = models.BooleanField(default=False)
    delivery_status = models.CharField(
        max_length=20,
        choices=DELIVERY_STATUS_CHOICES,
        default="failed",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["mobile", "purpose", "-created_at"], name="otp_mobile_purpose_idx"),
        ]

    def __str__(self):
        masked = f"******{self.mobile[-4:]}" if len(self.mobile) >= 4 else "****"
        return f"OTP #{self.id} ({self.purpose}) {masked} [{self.delivery_status}]"




