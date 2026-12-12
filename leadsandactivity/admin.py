from django.contrib import admin
from .models import VisitorLocation, LeadProfile, VisitorActivityLog


@admin.register(VisitorLocation)
class VisitorLocationAdmin(admin.ModelAdmin):
    list_display = ("session_id", "user", "area", "city", "state", "is_active", "updated_at")
    list_filter = ("is_active", "city", "state")
    search_fields = ("session_id", "user__username", "user__email", "city", "area", "formatted_address")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(LeadProfile)
class LeadProfileAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "guest_name",
        "guest_email",
        "guest_phone",
        "user",
        "lead_stage",
        "last_city",
        "total_searches",
        "total_property_views",
        "total_booking_attempts",
        "last_seen_at",
    )
    list_filter = ("lead_stage", "last_city")
    search_fields = ("session_id", "guest_name", "guest_email", "guest_phone", "user__username", "user__email")
    readonly_fields = ("id", "created_at", "last_seen_at")


@admin.register(VisitorActivityLog)
class VisitorActivityLogAdmin(admin.ModelAdmin):
    list_display = (
        "event_type",
        "property_type",
        "property_name",
        "search_query",
        "user",
        "guest_email",
        "guest_phone",
        "booking_reference",
        "outcome_status",
        "created_at",
    )
    list_filter = ("event_type", "property_type", "outcome_status", "category")
    search_fields = (
        "session_id",
        "search_id",
        "guest_email",
        "guest_phone",
        "property_name",
        "search_query",
        "booking_id",
        "booking_reference",
    )
    readonly_fields = ("id", "created_at")
