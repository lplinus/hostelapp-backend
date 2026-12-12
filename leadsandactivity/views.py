from django.db import transaction
from django.db.models import Q
from rest_framework import permissions, status, views
from rest_framework.response import Response

from .models import VisitorLocation, LeadProfile, VisitorActivityLog
from .serializers import VisitorLocationSerializer, VisitorActivityLogSerializer


def _resolve_session_id(request, data=None) -> str:
    sid = ""
    if data:
        sid = (data.get("session_id") or "").strip()
    if not sid:
        sid = (request.query_params.get("session_id") or "").strip()
    if not sid:
        sid = (request.headers.get("X-Visitor-Session") or "").strip()
    if not sid:
        if not request.session.session_key:
            request.session.create()
        sid = request.session.session_key or ""
    return sid


def _extract_client_ip(request):
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR") or None


def _get_or_create_lead(
    session_id,
    user=None,
    email="",
    phone="",
    name="",
    city="",
    lat=None,
    lng=None,
    page_url="",
    referrer="",
    utm_source="",
    utm_medium="",
    utm_campaign="",
    ip_address=None,
    user_agent="",
):
    clean_email = (email or "").strip().lower()
    clean_phone = (phone or "").strip()

    q = Q()
    if clean_email:
        q |= Q(guest_email__iexact=clean_email)
    if clean_phone:
        q |= Q(guest_phone=clean_phone)
    if user and user.is_authenticated:
        q |= Q(user=user)
    if session_id:
        q |= Q(session_id=session_id)

    lead = LeadProfile.objects.filter(q).order_by("-last_seen_at").first() if q else None
    if not lead:
        lead = LeadProfile.objects.create(
            session_id=session_id,
            user=user if (user and user.is_authenticated) else None,
            guest_name=(name or "").strip(),
            guest_email=clean_email,
            guest_phone=clean_phone,
            last_city=(city or "").strip(),
            last_latitude=lat,
            last_longitude=lng,
            first_page_url=(page_url or "")[:500],
            last_page_url=(page_url or "")[:500],
            referrer=(referrer or "")[:500],
            utm_source=(utm_source or "")[:120],
            utm_medium=(utm_medium or "")[:120],
            utm_campaign=(utm_campaign or "")[:120],
            ip_address=ip_address,
            user_agent=user_agent or "",
        )
        return lead

    updated_fields = []
    if user and user.is_authenticated and not lead.user_id:
        lead.user = user
        updated_fields.append("user")
    if clean_email and not lead.guest_email:
        lead.guest_email = clean_email
        updated_fields.append("guest_email")
    if clean_phone and not lead.guest_phone:
        lead.guest_phone = clean_phone
        updated_fields.append("guest_phone")
    if name and not lead.guest_name:
        lead.guest_name = name.strip()
        updated_fields.append("guest_name")
    if city:
        lead.last_city = city.strip()
        updated_fields.append("last_city")
    if lat is not None and lng is not None:
        lead.last_latitude = lat
        lead.last_longitude = lng
        updated_fields.extend(["last_latitude", "last_longitude"])
    if page_url:
        if not lead.first_page_url:
            lead.first_page_url = page_url[:500]
            updated_fields.append("first_page_url")
        lead.last_page_url = page_url[:500]
        updated_fields.append("last_page_url")
    if referrer and not lead.referrer:
        lead.referrer = referrer[:500]
        updated_fields.append("referrer")
    if utm_source and not lead.utm_source:
        lead.utm_source = utm_source[:120]
        updated_fields.append("utm_source")
    if utm_medium and not lead.utm_medium:
        lead.utm_medium = utm_medium[:120]
        updated_fields.append("utm_medium")
    if utm_campaign and not lead.utm_campaign:
        lead.utm_campaign = utm_campaign[:120]
        updated_fields.append("utm_campaign")
    if ip_address and not lead.ip_address:
        lead.ip_address = ip_address
        updated_fields.append("ip_address")
    if user_agent and not lead.user_agent:
        lead.user_agent = user_agent
        updated_fields.append("user_agent")
    if updated_fields:
        lead.save(update_fields=list(dict.fromkeys(updated_fields)))
    return lead


class VisitorLocationAPIView(views.APIView):
    """
    GET: Fetch the active VisitorLocation for the current session/user.
    POST: Store/update live GPS coordinates and address for the visitor session.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        session_id = _resolve_session_id(request)
        q = Q(session_id=session_id)
        if request.user.is_authenticated:
            q |= Q(user=request.user)
        loc = VisitorLocation.objects.filter(q, is_active=True).order_by("-updated_at").first()
        if not loc:
            return Response({"location": None}, status=status.HTTP_200_OK)
        return Response({"location": VisitorLocationSerializer(loc).data}, status=status.HTTP_200_OK)

    @transaction.atomic
    def post(self, request):
        session_id = _resolve_session_id(request, request.data)
        user = request.user if request.user.is_authenticated else None

        lat = request.data.get("latitude") or request.data.get("lat")
        lng = request.data.get("longitude") or request.data.get("lng")
        area = (request.data.get("area") or "").strip()
        city = (request.data.get("city") or "").strip()
        state = (request.data.get("state") or "").strip()
        country = (request.data.get("country") or "").strip()
        formatted_address = (request.data.get("formatted_address") or "").strip()

        # Best-effort server-side reverse geocoding when client only sends lat/lng
        if lat is not None and lng is not None and not (city or formatted_address):
            try:
                import urllib.request
                import json

                geo_url = (
                    f"https://nominatim.openstreetmap.org/reverse"
                    f"?format=jsonv2&lat={float(lat)}&lon={float(lng)}&zoom=14&addressdetails=1"
                )
                req = urllib.request.Request(
                    geo_url,
                    headers={"User-Agent": "StayNest/1.0 (location-lookup)"},
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    geo = json.loads(resp.read().decode("utf-8"))
                    addr = geo.get("address") or {}
                    area = area or addr.get("suburb") or addr.get("neighbourhood") or addr.get("road") or ""
                    city = city or addr.get("city") or addr.get("town") or addr.get("village") or addr.get("state_district") or ""
                    state = state or addr.get("state") or ""
                    country = country or addr.get("country") or ""
                    formatted_address = formatted_address or geo.get("display_name") or ""
            except Exception:
                pass

        serializer = VisitorLocationSerializer(
            data={
                "session_id": session_id,
                "latitude": round(float(lat), 6) if lat is not None else lat,
                "longitude": round(float(lng), 6) if lng is not None else lng,
                "area": area[:150],
                "city": city[:150],
                "state": state[:150],
                "country": country[:100],
                "formatted_address": formatted_address,
            }
        )
        serializer.is_valid(raise_exception=True)

        VisitorLocation.objects.filter(session_id=session_id, is_active=True).update(is_active=False)
        loc = serializer.save(user=user, is_active=True)
        return Response({"location": VisitorLocationSerializer(loc).data}, status=status.HTTP_200_OK)


class VisitorActivityLogAPIView(views.APIView):
    """
    POST: Record a visitor search, property click, lead contact capture,
    or booking funnel event (never deleted on booking expiration).
    """

    permission_classes = [permissions.AllowAny]

    @transaction.atomic
    def post(self, request):
        session_id = _resolve_session_id(request, request.data)
        user = request.user if request.user.is_authenticated else None

        payload = dict(request.data)
        payload["session_id"] = session_id

        # Auto-resolve property_slug from metadata.href on click if not already set
        meta = dict(payload.get("metadata") or {})
        prop_slug = (payload.get("property_slug") or "").strip()
        prop_type = (payload.get("property_type") or "general").strip()
        if not prop_slug and meta.get("href"):
            href_clean = str(meta["href"]).split("?")[0].strip("/")
            parts = [p for p in href_clean.split("/") if p]
            if len(parts) >= 2 and parts[0] in ("hotels", "vacanationalrental"):
                prop_type = "hotel" if parts[0] == "hotels" else "vacation_rental"
                prop_slug = parts[1]
                payload["property_type"] = prop_type
                payload["property_slug"] = prop_slug

        # Auto-resolve property_id and property_name from property_slug
        if prop_slug and not payload.get("property_name"):
            try:
                if prop_type == "hotel":
                    from hotels.models import Hotel
                    obj = Hotel.objects.filter(slug=prop_slug).values("id", "name").first()
                    if obj:
                        payload["property_id"] = str(obj["id"])
                        payload["property_name"] = obj["name"]
                elif prop_type == "vacation_rental":
                    from vacanationrentals.models import VacationRental
                    obj = VacationRental.objects.filter(slug=prop_slug).values("id", "title").first()
                    if obj:
                        payload["property_id"] = str(obj["id"])
                        payload["property_name"] = obj["title"]
                elif prop_type == "hostel":
                    from hostels.models import Hostel
                    obj = Hostel.objects.filter(slug=prop_slug).values("id", "name").first()
                    if obj:
                        payload["property_id"] = str(obj["id"])
                        payload["property_name"] = obj["name"]
            except Exception:
                pass

        if user:
            if not payload.get("guest_email") and getattr(user, "email", None):
                payload["guest_email"] = user.email
            if not payload.get("guest_phone") and getattr(user, "phone", None):
                payload["guest_phone"] = user.phone
            if not meta.get("guest_name"):
                full_name = f"{getattr(user, 'first_name', '')} {getattr(user, 'last_name', '')}".strip()
                meta["guest_name"] = full_name or user.username
        payload["metadata"] = meta

        ip_address = _extract_client_ip(request)
        user_agent = (request.META.get("HTTP_USER_AGENT") or "")[:1000]

        serializer = VisitorActivityLogSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        vd = serializer.validated_data

        has_lead_contact = bool(vd.get("guest_email") or vd.get("guest_phone"))
        event_type = vd["event_type"]
        lead = None
        if has_lead_contact or event_type in (
            VisitorActivityLog.EventType.LEAD_CAPTURED,
            VisitorActivityLog.EventType.BOOKING_CREATED,
            VisitorActivityLog.EventType.PAYMENT_INITIATED,
            VisitorActivityLog.EventType.BOOKING_CONFIRMED,
            VisitorActivityLog.EventType.BOOKING_EXPIRED,
            VisitorActivityLog.EventType.BOOKING_CANCELLED,
        ):
            lead = _get_or_create_lead(
                session_id=session_id,
                user=user,
                email=vd.get("guest_email", ""),
                phone=vd.get("guest_phone", ""),
                name=(vd.get("metadata") or {}).get("guest_name", ""),
                lat=vd.get("latitude"),
                lng=vd.get("longitude"),
                page_url=vd.get("page_url", ""),
                referrer=vd.get("referrer", ""),
                utm_source=vd.get("utm_source", ""),
                utm_medium=vd.get("utm_medium", ""),
                utm_campaign=vd.get("utm_campaign", ""),
                ip_address=ip_address,
                user_agent=user_agent,
            )

            if event_type in (VisitorActivityLog.EventType.SEARCH, VisitorActivityLog.EventType.CATEGORY_SWITCH):
                lead.total_searches += 1
            elif event_type == VisitorActivityLog.EventType.PROPERTY_VIEW:
                lead.total_property_views += 1
            elif event_type in (
                VisitorActivityLog.EventType.BOOKING_CREATED,
                VisitorActivityLog.EventType.PAYMENT_INITIATED,
            ):
                lead.total_booking_attempts += 1

            if event_type == VisitorActivityLog.EventType.BOOKING_CONFIRMED:
                lead.lead_stage = LeadProfile.LeadStage.CONVERTED
            elif event_type in (
                VisitorActivityLog.EventType.BOOKING_EXPIRED,
                VisitorActivityLog.EventType.BOOKING_CANCELLED,
            ):
                if lead.lead_stage != LeadProfile.LeadStage.CONVERTED:
                    lead.lead_stage = LeadProfile.LeadStage.ABANDONED
            elif event_type in (
                VisitorActivityLog.EventType.BOOKING_CREATED,
                VisitorActivityLog.EventType.PAYMENT_INITIATED,
            ):
                if lead.lead_stage != LeadProfile.LeadStage.CONVERTED:
                    lead.lead_stage = LeadProfile.LeadStage.CHECKOUT_STARTED
            elif has_lead_contact:
                if lead.lead_stage in (LeadProfile.LeadStage.BROWSING, LeadProfile.LeadStage.ENGAGED):
                    lead.lead_stage = LeadProfile.LeadStage.LEAD_CAPTURED

            lead.save(
                update_fields=[
                    "lead_stage",
                    "total_searches",
                    "total_property_views",
                    "total_booking_attempts",
                ]
            )

        activity = serializer.save(lead=lead, user=user, ip_address=ip_address, user_agent=user_agent)
        return Response(VisitorActivityLogSerializer(activity).data, status=status.HTTP_201_CREATED)
