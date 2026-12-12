import logging
from Hbackend.throttles import BookingOTPThrottle
from django.shortcuts import get_object_or_404
from django.db.models import Q, Exists, OuterRef
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import viewsets, permissions, decorators, status, filters, generics
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from django_filters.rest_framework import DjangoFilterBackend

from adsense.models import AdCampaign
from adsense.services import get_active_banner_property_ids
from .models import (
    Hotel,
    HotelRoomType,
    HotelImage,
    HotelBooking,
    HotelGuest,
    HotelPayment,
    HotelCancellation,
)
from .serializers import (
    HotelSerializer,
    HotelWriteSerializer,
    HotelRoomTypeSerializer,
    HotelImageSerializer,
    HotelBookingSerializer,
    HotelBookingCreateSerializer,
)
from .filters import HotelFilter
from Hbackend.pagination import TenResultsSetPagination

logger = logging.getLogger(__name__)


def _ensure_hotel_owner(user, hotel):
    """Only the hotel's owner (or staff) may modify the hotel and its rooms/images."""
    if not user.is_staff and getattr(hotel, "owner_id", None) != user.id:
        raise PermissionDenied("You do not own this hotel.")


class HotelViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Hotel property management and public discovery.
    - Public: list & retrieve active/approved hotels.
    - Authenticated: create and manage hotel properties.
    """
    queryset = (
        Hotel.objects.select_related("city", "area")
        .prefetch_related("amenities", "images", "room_types")
        .all()
    )
    serializer_class = HotelSerializer
    pagination_class = TenResultsSetPagination
    lookup_field = "slug"
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_class = HotelFilter
    search_fields = ["name", "city__name", "area__name", "address", "tagline"]
    ordering_fields = ["starting_price_per_night", "rating_avg", "star_rating", "created_at"]
    ordering = ["-is_featured", "-rating_avg"]

    def get_queryset(self):
        now = timezone.now()
        active_sponsored = AdCampaign.objects.filter(
            hotel=OuterRef("pk"),
            status=AdCampaign.CampaignStatus.ACTIVE,
            is_deleted=0,
            start_date__lte=now,
            end_date__gte=now,
        )
        qs = (
            Hotel.objects.select_related("city", "area")
            .prefetch_related("amenities", "images", "room_types")
            .annotate(is_sponsored=Exists(active_sponsored))
            .all()
        )
        if self.action in ["list", "retrieve"]:
            # On public pages only show approved and active properties
            qs = qs.filter(is_active=True, is_approved=True)
            # Mutual Exclusion: Exclude properties currently featured in the active Ad Banner
            if self.action == "list":
                city = (
                    self.request.query_params.get("city")
                    or self.request.query_params.get("search")
                    or self.request.query_params.get("q")
                    or ""
                ).strip()
                city_id = self.request.query_params.get("city_id")
                city_slug = self.request.query_params.get("city_slug")
                search_id = self.request.query_params.get("search_id") or self.request.query_params.get("banner_seed")
                banner_hotel_ids = get_active_banner_property_ids(
                    property_type="hotel",
                    city=city,
                    city_slug=city_slug,
                    city_id=city_id,
                    search_id=search_id,
                )
                if banner_hotel_ids:
                    qs = qs.exclude(id__in=banner_hotel_ids)
            return qs
        return qs

    def perform_create(self, serializer):
        kwargs = {"is_active": True, "is_approved": True}
        if self.request.user and self.request.user.is_authenticated:
            kwargs["owner"] = self.request.user
        serializer.save(**kwargs)

    def perform_update(self, serializer):
        obj = serializer.instance
        if not self.request.user.is_staff and obj.owner != self.request.user:
            raise PermissionDenied("You do not own this hotel.")
        serializer.save()

    def perform_destroy(self, instance):
        if not self.request.user.is_staff and instance.owner != self.request.user:
            raise PermissionDenied("You do not own this hotel.")
        instance.delete()

    @decorators.action(detail=False, methods=["get"], permission_classes=[permissions.IsAuthenticated], url_path="my-hotels")
    def my_hotels(self, request):
        """Returns hotels owned by the authenticated owner."""
        hotels = (
            Hotel.objects.filter(owner=request.user)
            .select_related("city", "area", "owner")
            .prefetch_related("amenities", "images", "room_types")
        )
        serializer = HotelSerializer(hotels, many=True, context={"request": request})
        return Response(serializer.data)

    def get_object(self):
        """Allow lookup by both UUID (id) and slug for flexible frontend routing."""
        queryset = self.filter_queryset(self.get_queryset())
        lookup_val = self.kwargs.get(self.lookup_field) or self.kwargs.get("id") or self.kwargs.get("pk")
        
        # Check if UUID lookup
        try:
            import uuid
            uuid.UUID(str(lookup_val))
            obj = get_object_or_404(queryset, id=lookup_val)
        except (ValueError, TypeError):
            obj = get_object_or_404(queryset, slug=lookup_val)

        self.check_object_permissions(self.request, obj)
        return obj

    def get_permissions(self):
        if self.action in ["create", "update", "partial_update", "destroy"]:
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get_serializer_class(self):
        if self.action in ["create", "update", "partial_update"]:
            return HotelWriteSerializer
        return HotelSerializer

    @decorators.action(detail=False, methods=["get"], permission_classes=[permissions.AllowAny], url_path="featured")
    def featured(self, request):
        """Top featured hotels for home and landing pages."""
        hotels = self.get_queryset().filter(is_featured=True)[:6]
        serializer = HotelSerializer(hotels, many=True, context={"request": request})
        return Response(serializer.data)

    @decorators.action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="add-room-type")
    def add_room_type(self, request, slug=None):
        """Adds a new room type to an existing hotel."""
        hotel = self.get_object()
        _ensure_hotel_owner(request.user, hotel)
        serializer = HotelRoomTypeSerializer(data={**request.data, "hotel": hotel.id})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @decorators.action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="upload-images")
    def upload_images(self, request, slug=None):
        """Uploads multiple hotel photos via multipart form data."""
        hotel = self.get_object()
        _ensure_hotel_owner(request.user, hotel)
        image_files = []
        for key in ["images", "images[]", "image"]:
            if key in request.FILES:
                image_files.extend(request.FILES.getlist(key))
        for key in sorted(request.FILES.keys()):
            if key not in ["images", "images[]", "image"] and ("image" in key.lower() or "photo" in key.lower() or "file" in key.lower()):
                image_files.extend(request.FILES.getlist(key))

        if not image_files:
            return Response({"detail": "No image files provided."}, status=status.HTTP_400_BAD_REQUEST)

        from django.core.exceptions import ValidationError as DjangoValidationError
        from Hbackend.utils import validate_image_size
        from hostels.services import ImageUploadService
        import os

        room_type_id = request.data.get("room_type")
        room_type = HotelRoomType.objects.filter(id=room_type_id, hotel=hotel).first() if room_type_id else None

        try:
            for file_obj in image_files:
                validate_image_size(file_obj)
            HotelImage.validate_upload_quota(hotel, room_type=room_type, incoming_count=len(image_files))
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0] if getattr(exc, "messages", None) else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        existing_count = hotel.images.count()
        batch_items = [
            (
                file_obj,
                f"{hotel.slug or f'hotel-{hotel.id}'}-photo-{existing_count + idx + 1}{os.path.splitext(getattr(file_obj, 'name', 'image'))[1] or '.webp'}",
            )
            for idx, file_obj in enumerate(image_files)
        ]
        uploaded_results = ImageUploadService().upload_images_batch(
            batch_items,
            folder=f"hotels/{hotel.slug or f'hotel-{hotel.id}'}",
        )

        created = []
        for idx, res in enumerate(uploaded_results):
            img = HotelImage.objects.create(
                hotel=hotel,
                room_type=room_type,
                image=res["url"],
                provider=res["provider"],
                alt_text=f"{hotel.name} Photo {existing_count + idx + 1}",
                order=existing_count + idx,
                is_primary=(existing_count == 0 and idx == 0),
            )
            created.append(HotelImageSerializer(img, context={"request": request}).data)
        return Response(created, status=status.HTTP_201_CREATED)


class HotelImageViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing hotel images (upload, list, and delete).
    """
    queryset = HotelImage.objects.select_related("hotel", "room_type").all()
    serializer_class = HotelImageSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["hotel", "room_type"]

    def get_permissions(self):
        if self.action in ["create", "update", "partial_update", "destroy"]:
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def perform_update(self, serializer):
        _ensure_hotel_owner(self.request.user, serializer.instance.hotel)
        serializer.save()

    def perform_destroy(self, instance):
        _ensure_hotel_owner(self.request.user, instance.hotel)
        instance.delete()

    def create(self, request, *args, **kwargs):
        hotel_id = request.data.get("hotel")
        if not hotel_id:
            return Response({"detail": "hotel id is required."}, status=status.HTTP_400_BAD_REQUEST)

        hotel = get_object_or_404(Hotel, id=hotel_id)
        _ensure_hotel_owner(request.user, hotel)
        room_type_id = request.data.get("room_type")
        room_type = None
        if room_type_id:
            room_type = HotelRoomType.objects.filter(id=room_type_id, hotel=hotel).first()

        # Direct-to-cloud registration path (browser already uploaded to ImageKit/Cloudinary)
        raw_urls = request.data.get("image_urls")
        if isinstance(raw_urls, list) and len(raw_urls) > 0:
            clean_urls = [u for u in raw_urls if isinstance(u, str) and u.startswith(("https://", "http://"))]
            if not clean_urls:
                return Response({"detail": "Valid image_urls are required."}, status=status.HTTP_400_BAD_REQUEST)
            from django.core.exceptions import ValidationError as DjangoValidationError
            from cms.models import StorageSettings
            try:
                HotelImage.validate_upload_quota(hotel, room_type=room_type, incoming_count=len(clean_urls))
            except DjangoValidationError as exc:
                return Response({"detail": exc.messages[0] if getattr(exc, "messages", None) else str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            provider = request.data.get("provider") or StorageSettings.get_active_provider()
            existing_count = hotel.images.count()
            created = []
            for idx, url in enumerate(clean_urls):
                img = HotelImage.objects.create(
                    hotel=hotel,
                    room_type=room_type,
                    image=url,
                    provider=provider,
                    alt_text=f"{hotel.name} Photo {existing_count + idx + 1}",
                    order=existing_count + idx,
                    is_primary=(existing_count == 0 and idx == 0),
                )
                created.append(HotelImageSerializer(img, context={"request": request}).data)
            return Response(created, status=status.HTTP_201_CREATED)

        image_files = []
        for key in ["images", "images[]", "image"]:
            if key in request.FILES:
                image_files.extend(request.FILES.getlist(key))
        for key in sorted(request.FILES.keys()):
            if key not in ["images", "images[]", "image"] and ("image" in key.lower() or "photo" in key.lower() or "file" in key.lower()):
                image_files.extend(request.FILES.getlist(key))

        if not image_files:
            return Response({"detail": "No image files provided."}, status=status.HTTP_400_BAD_REQUEST)

        from django.core.exceptions import ValidationError as DjangoValidationError
        from Hbackend.utils import validate_image_size
        from hostels.services import ImageUploadService
        import os

        try:
            for file_obj in image_files:
                validate_image_size(file_obj)
            HotelImage.validate_upload_quota(hotel, room_type=room_type, incoming_count=len(image_files))
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0] if getattr(exc, "messages", None) else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        existing_count = hotel.images.count()
        batch_items = [
            (
                file_obj,
                f"{hotel.slug or f'hotel-{hotel.id}'}-photo-{existing_count + idx + 1}{os.path.splitext(getattr(file_obj, 'name', 'image'))[1] or '.webp'}",
            )
            for idx, file_obj in enumerate(image_files)
        ]
        uploaded_results = ImageUploadService().upload_images_batch(
            batch_items,
            folder=f"hotels/{hotel.slug or f'hotel-{hotel.id}'}",
        )

        created = []
        for idx, res in enumerate(uploaded_results):
            img = HotelImage.objects.create(
                hotel=hotel,
                room_type=room_type,
                image=res["url"],
                provider=res["provider"],
                alt_text=f"{hotel.name} Photo {existing_count + idx + 1}",
                order=existing_count + idx,
                is_primary=(existing_count == 0 and idx == 0),
            )
            created.append(HotelImageSerializer(img, context={"request": request}).data)
        return Response(created, status=status.HTTP_201_CREATED)


class HotelRoomTypeViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing hotel room types and inventories.
    """
    queryset = HotelRoomType.objects.select_related("hotel").prefetch_related("images").all()
    serializer_class = HotelRoomTypeSerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["hotel", "room_category", "bed_type", "is_available"]
    ordering_fields = ["base_price_per_night", "rooms_available"]

    def get_permissions(self):
        if self.action in ["create", "update", "partial_update", "destroy"]:
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def perform_create(self, serializer):
        _ensure_hotel_owner(self.request.user, serializer.validated_data.get("hotel"))
        serializer.save()

    def perform_update(self, serializer):
        _ensure_hotel_owner(self.request.user, serializer.instance.hotel)
        serializer.save()

    def perform_destroy(self, instance):
        _ensure_hotel_owner(self.request.user, instance.hotel)
        instance.delete()


class HotelBookingViewSet(viewsets.ModelViewSet):
    """
    ViewSet for hotel reservations:
    - Guests can create bookings atomically after OTP verification.
    - Owners & Guests can view bookings without filter exclusion.
    - Provides OTP verification endpoints mirroring the hostel booking pipeline.
    """
    queryset = (
        HotelBooking.objects.select_related(
            "hotel", "room_type", "user", "owner", "guest_details", "payment_details", "cancellation_details"
        )
        .order_by("-created_at")
    )
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = {
        "status": ["exact"],
        "check_in_date": ["gte", "lte", "exact"],
        "check_out_date": ["gte", "lte", "exact"],
        "hotel": ["exact"],
    }
    search_fields = [
        "booking_reference",
        "hotel__name",
        "guest_details__guest_name",
        "guest_details__guest_email",
        "guest_details__mobile_number",
    ]
    ordering_fields = ["created_at", "check_in_date", "total_amount"]

    def get_permissions(self):
        if self.action in [
            "create",
            "send_otp",
            "verify_otp",
            "send_email_otp",
            "verify_email_otp",
            "check_availability",
        ]:
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    def get_serializer_class(self):
        if self.action == "create":
            return HotelBookingCreateSerializer
        return HotelBookingSerializer

    def get_queryset(self):
        user = self.request.user
        qs = (
            HotelBooking.objects.select_related(
                "hotel", "room_type", "user", "owner", "guest_details", "payment_details", "cancellation_details"
            )
            .order_by("-created_at")
        )
        if user.is_staff:
            return qs
        if user.is_authenticated:
            from django.db.models import Q
            return qs.filter(Q(user=user) | Q(owner=user) | Q(hotel__owner=user))
        return qs.none()

    # Direct PUT/PATCH/DELETE on a booking is limited to the property owner or staff.
    # Guests change their bookings through the dedicated actions (e.g. cancel).
    def _ensure_booking_manager(self, booking):
        user = self.request.user
        if user.is_staff or booking.owner_id == user.id or booking.hotel.owner_id == user.id:
            return
        raise PermissionDenied("You do not have permission to modify this booking.")

    def perform_update(self, serializer):
        self._ensure_booking_manager(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        self._ensure_booking_manager(instance)
        instance.delete()

    def create(self, request, *args, **kwargs):
        serializer = HotelBookingCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        booking = serializer.save()

        # Offload concurrent hotel booking processing, notifications, and QR generation to Celery
        from django.db import transaction
        from .tasks import process_hotel_booking_task

        transaction.on_commit(
            lambda: process_hotel_booking_task.delay(str(booking.id))
        )

        response_serializer = HotelBookingSerializer(booking, context={"request": request})
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)

    # ── OTP Verification Actions (mirroring working hostel pipeline) ───────────────

    @decorators.action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny], url_path="send_otp", throttle_classes=[BookingOTPThrottle])
    def send_otp(self, request):
        """Sends an OTP to the phone number for hotel booking verification."""
        phone = request.data.get("phone") or request.data.get("mobile_number")
        if not phone:
            return Response({"error": "phone is required"}, status=status.HTTP_400_BAD_REQUEST)

        from bookings.services.booking_otp_service import BookingOTPService
        try:
            BookingOTPService.send_booking_otp(phone)
            return Response({"message": "OTP sent successfully", "verified": False})
        except Exception:
            # Log the real error for developers; never send internal details to the browser.
            logger.exception("Booking OTP send failed")
            return Response(
                {"error": "Could not send the verification code. Please try again in a moment."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny], url_path="verify_otp")
    def verify_otp(self, request):
        """Verifies phone OTP for hotel booking."""
        phone = request.data.get("phone") or request.data.get("mobile_number")
        code = request.data.get("code") or request.data.get("otp")
        if not phone or not code:
            return Response({"error": "phone and code are required"}, status=status.HTTP_400_BAD_REQUEST)

        from bookings.services.booking_otp_service import BookingOTPService
        if BookingOTPService.verify_booking_otp(phone, str(code).strip()):
            return Response({"message": "Phone verified successfully", "verified": True})
        return Response({"error": "Invalid or expired OTP"}, status=status.HTTP_400_BAD_REQUEST)

    @decorators.action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny], url_path="send_email_otp", throttle_classes=[BookingOTPThrottle])
    def send_email_otp(self, request):
        """Sends an OTP to the email address for hotel booking verification."""
        email = request.data.get("email") or request.data.get("guest_email")
        guest_name = request.data.get("guest_name", "")
        if not email:
            return Response({"error": "email is required"}, status=status.HTTP_400_BAD_REQUEST)

        clean_email = email.strip().lower()
        if (
            request.user.is_authenticated
            and getattr(request.user, "is_email_verified", False)
            and request.user.email
            and request.user.email.strip().lower() == clean_email
        ):
            return Response({"message": "Email already verified via account", "verified": True})

        from bookings.services.booking_otp_service import BookingOTPService
        try:
            BookingOTPService.send_booking_email_otp(clean_email, guest_name=guest_name)
            return Response({"message": "OTP sent to your email successfully", "verified": False})
        except Exception:
            # Log the real error for developers; never send internal details to the browser.
            logger.exception("Booking OTP send failed")
            return Response(
                {"error": "Could not send the verification code. Please try again in a moment."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @decorators.action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny], url_path="verify_email_otp")
    def verify_email_otp(self, request):
        """Verifies email OTP for hotel booking."""
        email = request.data.get("email") or request.data.get("guest_email")
        code = request.data.get("code") or request.data.get("otp")
        if not email or not code:
            return Response({"error": "email and code are required"}, status=status.HTTP_400_BAD_REQUEST)

        clean_email = email.strip().lower()
        clean_code = str(code).strip()
        from bookings.services.booking_otp_service import BookingOTPService
        if BookingOTPService.verify_booking_email_otp(clean_email, clean_code):
            if request.user.is_authenticated and request.user.email and request.user.email.strip().lower() == clean_email:
                request.user.is_email_verified = True
                request.user.save(update_fields=["is_email_verified"])
            return Response({"message": "Email verified successfully", "verified": True})
        return Response({"error": "Invalid or expired OTP code"}, status=status.HTTP_400_BAD_REQUEST)

    # ── Owner Dashboard Actions (ensuring hotel bookings are not filtered out) ───

    @decorators.action(detail=False, methods=["get"], permission_classes=[permissions.IsAuthenticated], url_path="my-bookings")
    def my_bookings(self, request):
        """
        Returns hotel reservations for the current user.
        If the user is an owner, returns their hosted properties' bookings alongside any personal bookings.
        """
        from django.db.models import Q
        qs = self.get_queryset()
        status_param = request.query_params.get("status")
        if status_param and status_param != "all":
            qs = qs.filter(status=status_param)
        search_param = request.query_params.get("search")
        if search_param:
            search_param = search_param.strip()
            qs = qs.filter(
                Q(booking_reference__icontains=search_param)
                | Q(hotel__name__icontains=search_param)
                | Q(room_type__name__icontains=search_param)
                | Q(guest_details__guest_name__icontains=search_param)
            )
        serializer = HotelBookingSerializer(qs, many=True, context={"request": request})
        return Response(serializer.data)

    @decorators.action(detail=False, methods=["get"], permission_classes=[permissions.IsAuthenticated], url_path="hosted-bookings")
    def hosted_bookings(self, request):
        """Returns bookings received by the owner for their hotels."""
        from django.db.models import Q
        qs = self.get_queryset().filter(Q(owner=request.user) | Q(hotel__owner=request.user))
        status_param = request.query_params.get("status")
        if status_param and status_param != "all":
            qs = qs.filter(status=status_param)
        search_param = request.query_params.get("search")
        if search_param:
            search_param = search_param.strip()
            qs = qs.filter(
                Q(booking_reference__icontains=search_param)
                | Q(hotel__name__icontains=search_param)
                | Q(room_type__name__icontains=search_param)
                | Q(guest_details__guest_name__icontains=search_param)
            )
        serializer = HotelBookingSerializer(qs, many=True, context={"request": request})
        return Response(serializer.data)

    @decorators.action(detail=False, methods=["get"], permission_classes=[permissions.IsAuthenticated], url_path="owner")
    def owner(self, request):
        """Mirrors /api/bookings/owner/ so hotel bookings can be queried identically."""
        return self.hosted_bookings(request)

    @decorators.action(detail=False, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="checkin")
    def checkin(self, request):
        """Marks a CONFIRMED hotel reservation as checked-in, only during the stay dates."""
        from django.db import transaction
        from Hbackend.booking_policies import check_in_window_error

        booking_id = request.data.get("booking_id")
        if not booking_id:
            return Response({"error": "booking_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        booking_id_str = str(booking_id).strip()
        lookup = (
            {"booking_reference": booking_id_str.upper()}
            if booking_id_str.upper().startswith("HTL-")
            else {"id": booking_id_str}
        )

        with transaction.atomic():
            try:
                booking = HotelBooking.objects.select_for_update().select_related("hotel").get(**lookup)
            except (HotelBooking.DoesNotExist, ValueError, DjangoValidationError):
                return Response({"error": "Hotel booking not found"}, status=status.HTTP_404_NOT_FOUND)

            if not request.user.is_staff and booking.owner_id != request.user.id and getattr(booking.hotel, "owner_id", None) != request.user.id:
                raise PermissionDenied("You do not have permission to check-in this hotel booking.")

            if booking.status == HotelBooking.BookingStatus.CHECKED_IN:
                return Response({"error": "Booking already checked in"}, status=status.HTTP_400_BAD_REQUEST)
            if booking.status != HotelBooking.BookingStatus.CONFIRMED:
                return Response(
                    {"error": f"Only confirmed bookings can be checked in. This booking is '{booking.get_status_display()}'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            window_error = check_in_window_error(booking.check_in_date, booking.check_out_date)
            if window_error:
                return Response({"error": window_error}, status=status.HTTP_400_BAD_REQUEST)

            booking.status = HotelBooking.BookingStatus.CHECKED_IN
            booking.save(update_fields=["status"])
            # Pay-at-hotel bookings are NOT auto-marked paid here any more.
            # The owner records the real payment with the "record-payment" action.

        return Response({"message": "Check-in successful", "booking_id": booking.id})

    @decorators.action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="record-payment")
    def record_payment(self, request, pk=None):
        """Owner records that a pay-at-hotel / on-arrival booking has actually been paid."""
        booking = get_object_or_404(HotelBooking.objects.select_related("hotel"), id=pk)
        self._ensure_booking_manager(booking)

        payment = getattr(booking, "payment_details", None)
        if not payment:
            return Response({"error": "No payment record for this booking."}, status=status.HTTP_400_BAD_REQUEST)
        if payment.payment_status == HotelPayment.PaymentStatus.PAID:
            return Response({"error": "This booking is already marked as paid."}, status=status.HTTP_400_BAD_REQUEST)
        if booking.status in [HotelBooking.BookingStatus.CANCELLED, HotelBooking.BookingStatus.NO_SHOW]:
            return Response({"error": "Cannot record payment for a cancelled / no-show booking."}, status=status.HTTP_400_BAD_REQUEST)

        reference = str(request.data.get("reference") or "").strip()[:100]
        payment.payment_status = HotelPayment.PaymentStatus.PAID
        payment.paid_at = timezone.now()
        update_fields = ["payment_status", "paid_at"]
        if reference:
            payment.transaction_id = reference
            update_fields.append("transaction_id")
        payment.save(update_fields=update_fields)

        serializer = HotelBookingSerializer(booking, context={"request": request})
        return Response(serializer.data)

    @decorators.action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="cancel")
    def cancel(self, request, pk=None):
        """Cancels a booking that has not started yet and records the policy-based refund."""
        from django.db import transaction
        from Hbackend.booking_policies import calculate_refund

        CANCELLABLE = [
            HotelBooking.BookingStatus.PENDING,
            HotelBooking.BookingStatus.PAYMENT_INITIATED,
            HotelBooking.BookingStatus.CONFIRMED,
        ]

        with transaction.atomic():
            # Lock the row so two simultaneous cancels can't both run.
            booking = get_object_or_404(
                HotelBooking.objects.select_for_update().select_related("hotel"), id=pk
            )
            user = request.user
            is_guest = booking.user_id is not None and booking.user_id == user.id
            is_property = (
                user.is_staff
                or booking.owner_id == user.id
                or getattr(booking.hotel, "owner_id", None) == user.id
            )
            if not is_guest and not is_property:
                return Response({"detail": "You do not own this booking."}, status=status.HTTP_403_FORBIDDEN)

            if booking.status == HotelBooking.BookingStatus.CANCELLED:
                return Response({"detail": "This booking is already cancelled."}, status=status.HTTP_400_BAD_REQUEST)
            if booking.status not in CANCELLABLE:
                return Response(
                    {"detail": f"A booking that is '{booking.get_status_display()}' can no longer be cancelled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            reason = request.data.get("reason") or "Cancelled by user"
            cancelled_by_property = is_property and not is_guest

            payment = getattr(booking, "payment_details", None)
            paid_amount = (
                payment.total_amount
                if payment and payment.payment_status == HotelPayment.PaymentStatus.PAID
                else 0
            )
            refund_amount = calculate_refund(
                getattr(booking.hotel, "cancellation_policy", "non_refundable"),
                paid_amount,
                booking.check_in_date,
                cancelled_by_property=cancelled_by_property,
            )

            booking.status = HotelBooking.BookingStatus.CANCELLED
            booking.save(update_fields=["status"])
            # Availability is date-based (overlapping active bookings), so the cancelled
            # booking frees its rooms automatically; there is no counter to update.

            HotelCancellation.objects.create(
                booking=booking,
                cancelled_by=(
                    HotelCancellation.CancelledBy.HOTEL_ADMIN
                    if cancelled_by_property
                    else HotelCancellation.CancelledBy.GUEST
                ),
                reason=reason,
                refund_amount=refund_amount,
                refund_status=HotelCancellation.RefundStatus.PENDING,
            )

        serializer = HotelBookingSerializer(booking, context={"request": request})
        return Response(serializer.data)

    @decorators.action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated], url_path="initiate-payment")
    def initiate_payment(self, request, pk=None):
        """
        Transition a pending hotel booking to 'payment_initiated' and extend expiry by +20 minutes
        (capped at 45 minutes total from creation).
        """
        from datetime import timedelta

        with transaction.atomic():
            booking = get_object_or_404(HotelBooking.objects.select_for_update(), id=pk)

            # Only the guest who made the booking (or staff) can move it into payment.
            if not request.user.is_staff and booking.user_id != request.user.id:
                return Response({"detail": "You do not own this booking."}, status=status.HTTP_403_FORBIDDEN)

            if booking.status not in [HotelBooking.BookingStatus.PENDING, HotelBooking.BookingStatus.PAYMENT_INITIATED]:
                return Response(
                    {"error": f"Booking is '{booking.status}'. Cannot initiate payment."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.now()
            if booking.expires_at and booking.expires_at <= now:
                return Response(
                    {"error": "Booking hold has expired. Please create a new booking."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            extended_expiry = now + timedelta(minutes=20)
            max_expiry = (booking.created_at or now) + timedelta(minutes=45)
            booking.expires_at = min(extended_expiry, max_expiry)
            booking.status = HotelBooking.BookingStatus.PAYMENT_INITIATED
            booking.save(update_fields=["status", "expires_at"])

        return Response(
            {
                "message": "Payment initiated. Expiry extended.",
                "booking_id": str(booking.id),
                "status": booking.status,
                "expires_at": booking.expires_at.isoformat() if booking.expires_at else None,
            },
            status=status.HTTP_200_OK,
        )

    @decorators.action(
        detail=False, methods=["get", "post"], permission_classes=[permissions.AllowAny], url_path="check-availability"
    )
    def check_availability(self, request):
        """
        Check dynamic room inventory availability for a hotel room type and date range.
        Returns available status, available room count, and message.
        """
        data = request.data if request.method == "POST" else request.query_params
        hotel_id = data.get("hotel_id") or data.get("hotel")
        room_type_id = data.get("room_type_id") or data.get("room_type")
        check_in_str = data.get("check_in_date") or data.get("check_in")
        check_out_str = data.get("check_out_date") or data.get("check_out")
        rooms_requested = int(data.get("number_of_rooms") or data.get("rooms") or 1)

        if not room_type_id:
            return Response(
                {"available": False, "error": "room_type_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not check_in_str or not check_out_str:
            return Response(
                {"available": False, "error": "check_in_date and check_out_date are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from datetime import datetime
        from django.db.models import Sum, Value
        from django.db.models.functions import Coalesce

        try:
            if isinstance(check_in_str, str):
                check_in = datetime.strptime(check_in_str.split("T")[0], "%Y-%m-%d").date()
            else:
                check_in = check_in_str
            if isinstance(check_out_str, str):
                check_out = datetime.strptime(check_out_str.split("T")[0], "%Y-%m-%d").date()
            else:
                check_out = check_out_str
        except (ValueError, TypeError):
            return Response(
                {"available": False, "error": "Invalid date format. Use YYYY-MM-DD."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        today = timezone.now().date()
        if check_in < today:
            return Response(
                {"available": False, "error": "Check-in date cannot be in the past."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if check_in >= check_out or (check_out - check_in).days < 1:
            return Response(
                {"available": False, "error": "Minimum stay is 1 day. Check-out date must be strictly after check-in date."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            room_type = HotelRoomType.objects.select_related("hotel").get(id=room_type_id, is_available=True)
        except HotelRoomType.DoesNotExist:
            return Response(
                {"available": False, "error": "Selected room type is not available for this hotel."},
                status=status.HTTP_404_NOT_FOUND,
            )

        from django.db.models import Q

        now = timezone.now()
        active_hold_q = (
            Q(status__in=[HotelBooking.BookingStatus.CONFIRMED, HotelBooking.BookingStatus.CHECKED_IN])
            | (
                Q(status__in=[HotelBooking.BookingStatus.PENDING, HotelBooking.BookingStatus.PAYMENT_INITIATED])
                & (Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            )
        )

        overlapping_rooms = HotelBooking.objects.filter(
            active_hold_q,
            room_type=room_type,
            check_in_date__lt=check_out,
            check_out_date__gt=check_in,
        ).aggregate(
            total=Coalesce(Sum("number_of_rooms"), Value(0))
        )["total"]

        available_rooms = max(0, room_type.total_rooms - overlapping_rooms)
        is_available = available_rooms >= rooms_requested

        # Duplicate reservation check for logged-in user or provided guest details
        user = request.user if request.user.is_authenticated else None
        guest_email = (data.get("guest_email") or data.get("email") or (user.email if user else "")).strip().lower()
        mobile_number = (data.get("mobile_number") or data.get("phone") or (user.phone if user else "")).strip()

        dup_query = Q()
        if user:
            dup_query |= Q(user=user)
        if mobile_number:
            dup_query |= Q(guest_details__mobile_number=mobile_number)
        if guest_email:
            dup_query |= Q(guest_details__guest_email__iexact=guest_email)

        if dup_query:
            existing_booking = HotelBooking.objects.filter(
                dup_query,
                active_hold_q,
                hotel=room_type.hotel,
                check_in_date__lt=check_out,
                check_out_date__gt=check_in,
            ).first()

            if existing_booking:
                dup_msg = (
                    f"A booking already exists for this guest at {room_type.hotel.name} "
                    f"during the selected dates ({check_in} to {check_out}). "
                    f"You cannot have multiple active bookings at the same hotel for overlapping dates."
                )
                return Response(
                    {
                        "available": False,
                        "available_rooms": 0,
                        "requested_rooms": rooms_requested,
                        "room_type_id": str(room_type.id),
                        "room_type_name": room_type.name,
                        "hotel_id": str(room_type.hotel.id),
                        "hotel_name": room_type.hotel.name,
                        "error": dup_msg,
                        "message": dup_msg,
                    },
                    status=status.HTTP_200_OK,
                )

        if not is_available:
            sold_out_msg = (
                f"Sorry, suite '{room_type.name}' is sold out for {check_in} to {check_out}. "
                f"Only {available_rooms} room(s) available."
            )
            return Response(
                {
                    "available": False,
                    "available_rooms": available_rooms,
                    "requested_rooms": rooms_requested,
                    "room_type_id": str(room_type.id),
                    "room_type_name": room_type.name,
                    "hotel_id": str(room_type.hotel.id),
                    "hotel_name": room_type.hotel.name,
                    "error": sold_out_msg,
                    "message": sold_out_msg,
                },
                status=status.HTTP_200_OK,
            )

        return Response(
            {
                "available": True,
                "available_rooms": available_rooms,
                "requested_rooms": rooms_requested,
                "room_type_id": str(room_type.id),
                "room_type_name": room_type.name,
                "hotel_id": str(room_type.hotel.id),
                "hotel_name": room_type.hotel.name,
                "hold_minutes": 8,
                "hold_seconds": 480,
                "message": f"{available_rooms} room(s) available of type '{room_type.name}' for {check_in} to {check_out}.",
            },
            status=status.HTTP_200_OK,
        )


VALID_HOTEL_CATEGORIES = {
    "all",
    "popular",
    "most-booked",
    "trending",
    "near-you",
    "best",
    "featured",
    "new",
}


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    import math
    r = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _partition_hotel_ids_by_category(base_qs, lat=None, lng=None):
    """
    Deterministically partitions approved active hotels into mutually exclusive
    discovery buckets so the same hotel never appears in multiple category APIs.
    """
    import math
    from datetime import timedelta
    from django.db.models import Count

    now = timezone.now()
    recent_cutoff = now - timedelta(days=14)
    booked_statuses = [
        HotelBooking.BookingStatus.CONFIRMED,
        HotelBooking.BookingStatus.CHECKED_IN,
        HotelBooking.BookingStatus.CHECKED_OUT,
    ]

    rows = list(
        base_qs.annotate(
            bookings_count=Count(
                "bookings",
                filter=Q(bookings__status__in=booked_statuses),
                distinct=True,
            ),
            recent_bookings_count=Count(
                "bookings",
                filter=Q(
                    bookings__status__in=booked_statuses,
                    bookings__created_at__gte=recent_cutoff,
                ),
                distinct=True,
            ),
        ).values(
            "id",
            "is_featured",
            "is_toprated",
            "rating_avg",
            "rating_count",
            "star_rating",
            "latitude",
            "longitude",
            "created_at",
            "bookings_count",
            "recent_bookings_count",
        )
    )

    seen_ids = set()
    bucket_target = max(1, math.ceil(len(rows) / 6)) if rows else 0

    def take_unique(candidates, limit=None):
        picked = []
        for item in candidates:
            hid = item["id"]
            if hid in seen_ids:
                continue
            seen_ids.add(hid)
            picked.append(hid)
            if limit is not None and len(picked) >= limit:
                break
        return picked

    # When visitor coordinates are provided, assign Near You FIRST so the user
    # actually sees the hotels closest to their live location (while keeping 0 duplicates).
    near_you = []
    if lat is not None and lng is not None:
        def near_distance_sort_key(r):
            has_coords = r["latitude"] is not None and r["longitude"] is not None
            if has_coords:
                return (0, _haversine_km(lat, lng, float(r["latitude"]), float(r["longitude"])), -float(r["rating_avg"] or 0), str(r["id"]))
            return (1, 1e9, -float(r["rating_avg"] or 0), str(r["id"]))

        near_you = take_unique(sorted(rows, key=near_distance_sort_key), bucket_target)

    # 1. Popular
    popular = take_unique(
        sorted(
            rows,
            key=lambda r: (
                not r["is_featured"],
                -(r["rating_count"] or 0),
                -(r["bookings_count"] or 0),
                -float(r["rating_avg"] or 0),
                str(r["id"]),
            ),
        ),
        bucket_target,
    )

    # 2. Most Booked
    most_booked = take_unique(
        sorted(
            rows,
            key=lambda r: (
                -(r["bookings_count"] or 0),
                -(r["rating_count"] or 0),
                -float(r["rating_avg"] or 0),
                str(r["id"]),
            ),
        ),
        bucket_target,
    )

    # 3. Trending (recent 14-day bookings)
    trending = take_unique(
        sorted(
            rows,
            key=lambda r: (
                -(r["recent_bookings_count"] or 0),
                -(r["bookings_count"] or 0),
                -float(r["rating_avg"] or 0),
                str(r["id"]),
            ),
        ),
        bucket_target,
    )

    # 4. Near You fallback when lat/lng were not supplied
    if lat is None or lng is None:
        def near_partition_key(r):
            has_coords = r["latitude"] is not None and r["longitude"] is not None
            return (0 if has_coords else 1, -float(r["rating_avg"] or 0), str(r["id"]))

        near_you = take_unique(sorted(rows, key=near_partition_key), bucket_target)

    # 5. Best Hotels
    best = take_unique(
        sorted(
            rows,
            key=lambda r: (
                not r["is_toprated"],
                -float(r["rating_avg"] or 0),
                -(r["rating_count"] or 0),
                -(r["star_rating"] or 0),
                str(r["id"]),
            ),
        ),
        bucket_target,
    )

    # 6. Featured
    featured = take_unique(
        sorted(
            [r for r in rows if r["is_featured"]],
            key=lambda r: (-float(r["rating_avg"] or 0), -(r["rating_count"] or 0), str(r["id"])),
        ),
        bucket_target,
    )

    # 7. New (remaining newest hotels)
    new_hotels = take_unique(
        sorted(
            rows,
            key=lambda r: (-(r["created_at"].timestamp() if r["created_at"] else 0), str(r["id"])),
        )
    )

    return {
        "popular": popular,
        "most-booked": most_booked,
        "trending": trending,
        "near-you": near_you,
        "best": best,
        "featured": featured,
        "new": new_hotels,
    }


class HotelCategoryListView(generics.ListAPIView):
    """
    Public discovery endpoint: GET /api/hotels/category/<category_type>/
    Returns mutually exclusive hotel lists per category so no duplicate hotel
    appears across categories, while supporting HotelFilter & pagination.
    """
    serializer_class = HotelSerializer
    permission_classes = [permissions.AllowAny]
    pagination_class = TenResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_class = HotelFilter
    ordering_fields = ["starting_price_per_night", "rating_avg", "star_rating", "created_at"]

    def list(self, request, *args, **kwargs):
        category_type = (self.kwargs.get("category_type") or "").strip().lower().replace("_", "-")
        if category_type not in VALID_HOTEL_CATEGORIES:
            return Response(
                {
                    "detail": f"Invalid hotel category '{category_type}'.",
                    "valid_categories": sorted(VALID_HOTEL_CATEGORIES),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        from django.db.models import Case, When, IntegerField

        now = timezone.now()
        active_sponsored = AdCampaign.objects.filter(
            hotel=OuterRef("pk"),
            status=AdCampaign.CampaignStatus.ACTIVE,
            is_deleted=0,
            start_date__lte=now,
            end_date__gte=now,
        )
        base_qs = (
            Hotel.objects.select_related("city", "area")
            .prefetch_related("amenities", "images", "room_types")
            .annotate(is_sponsored=Exists(active_sponsored))
            .filter(is_active=True, is_approved=True)
        )

        city = (
            self.request.query_params.get("city")
            or self.request.query_params.get("search")
            or self.request.query_params.get("q")
            or ""
        ).strip()
        city_id = self.request.query_params.get("city_id")
        city_slug = self.request.query_params.get("city_slug")
        search_id = self.request.query_params.get("search_id") or self.request.query_params.get("banner_seed")
        banner_hotel_ids = get_active_banner_property_ids(
            property_type="hotel",
            city=city,
            city_slug=city_slug,
            city_id=city_id,
            search_id=search_id,
        )
        if banner_hotel_ids:
            base_qs = base_qs.exclude(id__in=banner_hotel_ids)

        category_type = (self.kwargs.get("category_type") or "all").strip().lower().replace("_", "-")
        if category_type == "all":
            return base_qs.order_by("-is_featured", "-rating_avg", "-created_at")

        lat = None
        lng = None
        try:
            if self.request.query_params.get("lat") and self.request.query_params.get("lng"):
                lat = float(self.request.query_params["lat"])
                lng = float(self.request.query_params["lng"])
        except (TypeError, ValueError):
            lat, lng = None, None

        # Fallback to stored VisitorLocation for this session/user if lat/lng not in query params
        if lat is None or lng is None:
            try:
                from leadsandactivity.models import VisitorLocation

                sid = (
                    self.request.query_params.get("session_id")
                    or self.request.headers.get("X-Visitor-Session")
                    or getattr(self.request.session, "session_key", None)
                    or ""
                ).strip()
                loc_q = Q()
                if sid:
                    loc_q |= Q(session_id=sid)
                if self.request.user and self.request.user.is_authenticated:
                    loc_q |= Q(user=self.request.user)
                if loc_q:
                    stored_loc = VisitorLocation.objects.filter(loc_q, is_active=True).order_by("-updated_at").first()
                    if stored_loc:
                        lat = float(stored_loc.latitude)
                        lng = float(stored_loc.longitude)
            except Exception:
                pass

        buckets = _partition_hotel_ids_by_category(base_qs, lat=lat, lng=lng)
        ordered_ids = buckets.get(category_type, [])
        if not ordered_ids:
            return base_qs.none()

        preserved_order = Case(
            *[When(id=pk, then=pos) for pos, pk in enumerate(ordered_ids)],
            output_field=IntegerField(),
        )
        return base_qs.filter(id__in=ordered_ids).order_by(preserved_order)
