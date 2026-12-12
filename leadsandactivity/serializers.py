from rest_framework import serializers
from .models import VisitorLocation, LeadProfile, VisitorActivityLog


class VisitorLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = VisitorLocation
        fields = (
            "id",
            "session_id",
            "latitude",
            "longitude",
            "area",
            "city",
            "state",
            "country",
            "formatted_address",
            "is_active",
            "updated_at",
        )
        read_only_fields = ("id", "updated_at")


class LeadProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadProfile
        fields = (
            "id",
            "session_id",
            "guest_name",
            "guest_email",
            "guest_phone",
            "last_city",
            "last_latitude",
            "last_longitude",
            "lead_stage",
            "total_searches",
            "total_property_views",
            "total_booking_attempts",
            "first_page_url",
            "last_page_url",
            "referrer",
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "ip_address",
            "user_agent",
            "last_seen_at",
            "created_at",
        )
        read_only_fields = ("id", "last_seen_at", "created_at")


class VisitorActivityLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = VisitorActivityLog
        fields = (
            "id",
            "lead",
            "session_id",
            "search_id",
            "guest_email",
            "guest_phone",
            "event_type",
            "property_type",
            "property_id",
            "property_slug",
            "property_name",
            "category",
            "search_query",
            "filters_json",
            "results_count",
            "latitude",
            "longitude",
            "booking_id",
            "booking_reference",
            "outcome_status",
            "page_url",
            "referrer",
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "ip_address",
            "user_agent",
            "metadata",
            "created_at",
        )
        read_only_fields = ("id", "lead", "created_at")
