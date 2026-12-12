import uuid
from django.conf import settings
from django.db import models


class VisitorLocation(models.Model):
    """
    Stores live browser geolocation and reverse-geocoded address for a visitor's
    session (and optionally user). Kept strictly separate from GuestProfile.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_id = models.CharField(max_length=128, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="visitor_locations",
    )
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    area = models.CharField(max_length=150, blank=True, default="")
    city = models.CharField(max_length=150, blank=True, default="", db_index=True)
    state = models.CharField(max_length=150, blank=True, default="")
    country = models.CharField(max_length=100, blank=True, default="")
    formatted_address = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["session_id", "is_active"]),
            models.Index(fields=["user", "is_active"]),
        ]

    def __str__(self):
        label = self.city or self.area or f"{self.latitude}, {self.longitude}"
        return f"VisitorLocation({self.session_id[:12]} -> {label})"


class LeadProfile(models.Model):
    """
    Persistent lead record stitched across anonymous sessions, logins,
    and returning visits by email/phone. Never deleted by booking expiry cleanup.
    """

    class LeadStage(models.TextChoices):
        BROWSING = "browsing", "Browsing"
        ENGAGED = "engaged", "Engaged"
        LEAD_CAPTURED = "lead_captured", "Lead Captured (Email/Phone)"
        CHECKOUT_STARTED = "checkout_started", "Checkout Started"
        ABANDONED = "abandoned", "Abandoned / Expired"
        CONVERTED = "converted", "Converted (Booked)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_id = models.CharField(max_length=128, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lead_profiles",
    )
    guest_name = models.CharField(max_length=255, blank=True, default="")
    guest_email = models.EmailField(blank=True, default="", db_index=True)
    guest_phone = models.CharField(max_length=20, blank=True, default="", db_index=True)
    last_city = models.CharField(max_length=150, blank=True, default="")
    last_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    last_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    lead_stage = models.CharField(
        max_length=30,
        choices=LeadStage.choices,
        default=LeadStage.BROWSING,
        db_index=True,
    )
    total_searches = models.PositiveIntegerField(default=0)
    total_property_views = models.PositiveIntegerField(default=0)
    total_booking_attempts = models.PositiveIntegerField(default=0)
    first_page_url = models.CharField(max_length=500, blank=True, default="")
    last_page_url = models.CharField(max_length=500, blank=True, default="")
    referrer = models.CharField(max_length=500, blank=True, default="")
    utm_source = models.CharField(max_length=120, blank=True, default="", db_index=True)
    utm_medium = models.CharField(max_length=120, blank=True, default="")
    utm_campaign = models.CharField(max_length=120, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")
    last_seen_at = models.DateTimeField(auto_now=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_seen_at"]
        indexes = [
            models.Index(fields=["guest_email", "guest_phone"]),
            models.Index(fields=["session_id", "user"]),
        ]

    def __str__(self):
        ident = self.guest_email or self.guest_phone or (self.user.username if self.user else self.session_id[:12])
        return f"LeadProfile({ident} [{self.lead_stage}])"


class VisitorActivityLog(models.Model):
    """
    Append-only event log capturing searches, property views, contact leads,
    and booking outcomes. Uses loose booking_id/reference fields so Celery
    booking cleanup never deletes lead/activity history.
    """

    class EventType(models.TextChoices):
        PAGE_VIEW = "page_view", "Page View"
        SEARCH = "search", "Search"
        CATEGORY_SWITCH = "category_switch", "Category Switch"
        PROPERTY_VIEW = "property_view", "Property View"
        CLICK = "click", "Click"
        SCROLL = "scroll", "Scroll"
        AVAILABILITY_CHECK = "availability_check", "Availability Check"
        LEAD_CAPTURED = "lead_captured", "Lead Captured"
        OTP_REQUESTED = "otp_requested", "OTP Requested"
        BOOKING_CREATED = "booking_created", "Booking Created"
        PAYMENT_INITIATED = "payment_initiated", "Payment Initiated"
        BOOKING_CONFIRMED = "booking_confirmed", "Booking Confirmed"
        BOOKING_EXPIRED = "booking_expired", "Booking Expired"
        BOOKING_CANCELLED = "booking_cancelled", "Booking Cancelled"

    class PropertyType(models.TextChoices):
        HOTEL = "hotel", "Hotel"
        VACATION_RENTAL = "vacation_rental", "Vacation Rental"
        HOSTEL = "hostel", "Hostel"
        GENERAL = "general", "General"

    class OutcomeStatus(models.TextChoices):
        BROWSING = "browsing", "Browsing"
        LEAD = "lead", "Lead"
        PENDING = "pending", "Pending"
        ABANDONED = "abandoned", "Abandoned"
        EXPIRED = "expired", "Expired"
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lead = models.ForeignKey(
        LeadProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activities",
    )
    session_id = models.CharField(max_length=128, db_index=True)
    search_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="visitor_activities",
    )
    guest_email = models.EmailField(blank=True, default="", db_index=True)
    guest_phone = models.CharField(max_length=20, blank=True, default="", db_index=True)

    event_type = models.CharField(max_length=32, choices=EventType.choices, db_index=True)
    property_type = models.CharField(
        max_length=24,
        choices=PropertyType.choices,
        default=PropertyType.GENERAL,
        db_index=True,
    )
    property_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    property_slug = models.CharField(max_length=255, blank=True, default="")
    property_name = models.CharField(max_length=255, blank=True, default="")

    category = models.CharField(max_length=64, blank=True, default="")
    search_query = models.CharField(max_length=255, blank=True, default="", db_index=True)
    filters_json = models.JSONField(default=dict, blank=True)
    results_count = models.PositiveIntegerField(null=True, blank=True)

    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    booking_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    booking_reference = models.CharField(max_length=64, blank=True, default="", db_index=True)
    outcome_status = models.CharField(
        max_length=24,
        choices=OutcomeStatus.choices,
        default=OutcomeStatus.BROWSING,
        db_index=True,
    )
    page_url = models.CharField(max_length=500, blank=True, default="")
    referrer = models.CharField(max_length=500, blank=True, default="")
    utm_source = models.CharField(max_length=120, blank=True, default="")
    utm_medium = models.CharField(max_length=120, blank=True, default="")
    utm_campaign = models.CharField(max_length=120, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["session_id", "event_type", "created_at"]),
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["booking_id"]),
        ]

    def __str__(self):
        return f"{self.event_type} ({self.property_type}) - {self.session_id[:12]}"
