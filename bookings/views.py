"""
Views for the Bookings application.
This module handles the creation, retrieval, and management of hostel bookings.
Includes support for guest bookings, OTP verification, and owner/staff dashboards.
"""

from rest_framework import viewsets, permissions, decorators, filters, status
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from .models import Booking, HostelInquiry
from .serializers import BookingSerializer, HostelInquirySerializer


class BookingViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Booking model.
    Provides standard CRUD operations and custom actions for booking management.
    Supports filtering, searching, and ordering of booking records.
    """

    queryset = Booking.objects.select_related("user", "hostel", "room_type").order_by(
        "-created_at"
    )
    serializer_class = BookingSerializer
    pagination_class = None
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_fields = {
        "check_in": ["gte", "lte", "exact"],
        "check_out": ["gte", "lte", "exact"],
        "created_at": ["gte", "lte", "exact"],
        "status": ["exact"],
        "booking_type": ["exact"],
    }
    search_fields = ["guest_name", "guest_email", "mobile_number", "hostel__name", "id"]
    ordering_fields = ["created_at", "check_in", "check_out", "total_price"]

    @staticmethod
    def _sign_checkout_token(booking_id) -> str:
        from django.core import signing
        return signing.dumps({"booking_id": str(booking_id)}, salt="hostel-booking-checkout")

    @staticmethod
    def _is_checkout_authorized(request, booking) -> bool:
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            if user.is_staff or booking.user_id == user.id:
                return True
        token = (
            request.data.get("checkout_token")
            or request.headers.get("X-Checkout-Token")
            or ""
        ).strip()
        if not token:
            return False
        from django.core import signing
        try:
            payload = signing.loads(token, salt="hostel-booking-checkout", max_age=3600)
            return str(payload.get("booking_id")) == str(booking.id)
        except Exception:
            return False

    def create(self, request, *args, **kwargs):
        from .services.recaptcha_service import RecaptchaService
        from django.db import transaction
        from rooms.models import RoomType

        RecaptchaService.verify(
            token=request.data.get("recaptcha_token"),
            action="booking",
        )
        with transaction.atomic():
            # Lock the room type row to prevent concurrent overbooking
            room_type_id = request.data.get("room_type")
            if room_type_id:
                RoomType.objects.select_for_update().filter(pk=room_type_id).first()
            response = super().create(request, *args, **kwargs)
            if isinstance(response.data, dict) and response.data.get("id"):
                response.data["checkout_token"] = self._sign_checkout_token(response.data["id"])
            return response

    def perform_create(self, serializer):
        from django.utils import timezone
        from datetime import timedelta
        from django.db import transaction
        from .tasks import process_booking_task

        # Default cooldown is 24 hours
        cooldown_time = timezone.now() + timedelta(hours=24)

        user = self.request.user if self.request.user.is_authenticated else None

        # If guest booking without login, check if an existing registered user matches email or mobile
        if not user:
            guest_email = serializer.validated_data.get("guest_email")
            mobile_number = serializer.validated_data.get("mobile_number")
            from accounts.models import User
            if guest_email:
                user = User.objects.filter(email__iexact=guest_email).first()
            if not user and mobile_number:
                user = User.objects.filter(phone=mobile_number).first()

        save_kwargs = {"cooldown_until": cooldown_time}
        hostel = serializer.validated_data.get("hostel")
        if hostel and hostel.owner:
            save_kwargs["owner"] = hostel.owner

        if user:
            save_kwargs["user"] = user
            if not serializer.validated_data.get("guest_name"):
                save_kwargs["guest_name"] = user.get_full_name() or user.username
            if not serializer.validated_data.get("guest_email") and user.email:
                save_kwargs["guest_email"] = user.email
            if not serializer.validated_data.get("mobile_number") and getattr(user, "phone", None):
                save_kwargs["mobile_number"] = user.phone

        # Initial status is always decided by the server, never by the client payload
        save_kwargs["status"] = "pending"
        # 8-minute booking hold window directly managed by the backend
        save_kwargs["expires_at"] = timezone.now() + timedelta(minutes=8)

        # If it's a visit request, set initial status as confirmed
        if serializer.validated_data.get("booking_type") == "visit":
            save_kwargs["status"] = "confirmed"

        booking = serializer.save(**save_kwargs)

        # Offload concurrent booking processing, notifications, and QR generation to Celery
        transaction.on_commit(
            lambda: process_booking_task.delay(str(booking.id))
        )

    def perform_update(self, serializer):
        obj = serializer.instance
        user = self.request.user
        if not user.is_staff:
            is_property_owner = obj.owner == user or obj.hostel.owner == user
            if not is_property_owner:
                if obj.user != user:
                    raise PermissionDenied("You do not own this booking.")
                # The guest who made the booking may only cancel it.
                # Confirming, completing or re-pricing is for the property owner / staff.
                changes = serializer.validated_data
                if set(changes.keys()) - {"status"} or changes.get("status") != "cancelled":
                    raise PermissionDenied("You can only cancel your own booking.")
        serializer.save()

    def perform_destroy(self, instance):
        if not self.request.user.is_staff:
            if (
                instance.user != self.request.user
                and instance.owner != self.request.user
                and instance.hostel.owner != self.request.user
            ):
                raise PermissionDenied("You do not own this booking.")
        instance.delete()

    def get_permissions(self):
        if self.action in [
            "create",
            "send_otp",
            "verify_otp",
            "send_email_otp",
            "verify_email_otp",
            "confirm_pay_at_property",
            "initiate_payment",
            "check_availability",
        ]:
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        user = self.request.user
        if user.is_staff:
            return super().get_queryset()

        if self.action in ["confirm_pay_at_property", "initiate_payment"]:
            return super().get_queryset()

        if user.is_anonymous:
            return super().get_queryset().none()

        from django.db.models import Q

        return super().get_queryset().filter(Q(user=user) | Q(owner=user) | Q(hostel__owner=user))

    @decorators.action(
        detail=False, methods=["get"], permission_classes=[permissions.IsAuthenticated]
    )
    def owner(self, request):
        """
        Custom action to retrieve all bookings for hostels owned by the authenticated user.
        """
        from django.db.models import Q

        bookings = (
            Booking.objects.filter(Q(owner=request.user) | Q(hostel__owner=request.user))
            .select_related("user", "owner", "hostel", "room_type")
            .order_by("-created_at")
        )
        serializer = self.get_serializer(bookings, many=True)
        return Response(serializer.data)

    @decorators.action(
        detail=False, methods=["post"], permission_classes=[permissions.IsAuthenticated]
    )
    def checkin(self, request):
        """
        Marks a booking as 'completed' (checked-in).
        Verification: Booking must be 'confirmed' and the user must be the hostel owner or staff.
        Accepts both full UUID and display-format IDs like 'STN-77D76716'.
        """
        booking_id = request.data.get("booking_id")
        if not booking_id:
            return Response({"error": "booking_id is required"}, status=400)

        booking_id = str(booking_id).strip()

        try:
            # If the booking_id is in display format (e.g. STN-77D76716),
            # strip the prefix and search by the first 8 hex chars of the UUID.
            if booking_id.upper().startswith("STN-"):
                short_hex = booking_id[4:].lower()  # e.g. "77d76716"
                booking = Booking.objects.get(id__startswith=short_hex)
            else:
                booking = Booking.objects.get(id=booking_id)
        except Booking.DoesNotExist:
            return Response({"error": "Booking not found"}, status=404)
        except Exception:
            return Response({"error": "Invalid booking ID format"}, status=400)

        if not request.user.is_staff and booking.owner != request.user and booking.hostel.owner != request.user:
            raise PermissionDenied(
                "You do not have permission to check-in this booking."
            )

        if booking.status == "completed":
            return Response({"error": "Booking already checked in"}, status=400)

        if booking.status != "confirmed":
            return Response(
                {"error": "Only confirmed bookings can be checked in"}, status=400
            )

        booking.status = "completed"
        # Mark payment as paid for "pay at hostel" bookings upon check-in
        if booking.payment_method == "on_arrival":
            booking.payment_status = "paid"
        booking.save()

        return Response({"message": "Check-in successful", "booking_id": booking.id})

    @decorators.action(
        detail=False, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def send_otp(self, request):
        """
        Sends an OTP to the provided phone number for booking verification.
        Includes a 24-hour duplicate booking check and a smart OTP skip for previous users.
        """
        phone = request.data.get("phone")

        if not phone:
            return Response({"error": "phone is required"}, status=400)

        # 1. Booking Cooldown Check (Using the new cooldown_until column)
        from django.utils import timezone

        recent_booking = (
            Booking.objects.filter(mobile_number=phone)
            .order_by("-created_at")
            .first()
        )

        if (
            recent_booking
            and recent_booking.cooldown_until
            and recent_booking.cooldown_until > timezone.now()
            and recent_booking.status not in ["completed", "cancelled"]
        ):
            remaining_seconds = int(
                (recent_booking.cooldown_until - timezone.now()).total_seconds()
            )
            return Response(
                {
                    "error": "You have a pending or recent booking. Please wait 24 hours before booking another hostel.",
                    "is_cooldown": True,
                    "remaining_seconds": remaining_seconds,
                    "cooldown_until": recent_booking.cooldown_until,
                },
                status=400,
            )

        # 2. Smart OTP: Check if already verified via previous successful booking
        if Booking.objects.filter(
            mobile_number=phone, status__in=["confirmed", "completed"]
        ).exists():
            return Response(
                {
                    "message": "Phone number already verified via previous booking",
                    "verified": True,
                }
            )

        from .services.booking_otp_service import BookingOTPService

        try:
            BookingOTPService.send_booking_otp(phone)
            return Response({"message": "OTP sent successfully", "verified": False})
        except Exception as e:
            return Response({"error": str(e)}, status=500)

    @decorators.action(
        detail=False, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def verify_otp(self, request):
        """
        Verifies the OTP sent to the user's phone.
        """
        phone = request.data.get("phone")
        code = request.data.get("code")
        if not phone or not code:
            return Response({"error": "phone and code are required"}, status=400)

        from .services.booking_otp_service import BookingOTPService

        if BookingOTPService.verify_booking_otp(phone, code):
            return Response({"message": "Phone verified successfully"})
        else:
            return Response({"error": "Invalid or expired OTP"}, status=400)

    @decorators.action(
        detail=False, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def send_email_otp(self, request):
        """
        Sends an OTP to the provided email address for booking verification.
        Includes a smart skip if the authenticated user has already verified their email.
        """
        email = request.data.get("email")
        guest_name = request.data.get("guest_name", "")

        if not email:
            return Response({"error": "email is required"}, status=400)

        clean_email = email.strip().lower()

        # Smart verification: If logged-in user already has verified matching email
        if (
            request.user.is_authenticated
            and getattr(request.user, "is_email_verified", False)
            and request.user.email
            and request.user.email.strip().lower() == clean_email
        ):
            return Response(
                {
                    "message": "Email already verified via account",
                    "verified": True,
                }
            )

        from .services.booking_otp_service import BookingOTPService

        try:
            BookingOTPService.send_booking_email_otp(clean_email, guest_name=guest_name)
            return Response({"message": "OTP sent to your email successfully", "verified": False})
        except Exception as e:
            return Response({"error": str(e)}, status=500)

    @decorators.action(
        detail=False, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def verify_email_otp(self, request):
        """
        Verifies the OTP sent to the user's email.
        """
        email = request.data.get("email")
        code = request.data.get("code")

        if not email or not code:
            return Response({"error": "email and code are required"}, status=400)

        clean_email = email.strip().lower()
        clean_code = str(code).strip()

        from .services.booking_otp_service import BookingOTPService

        if BookingOTPService.verify_booking_email_otp(clean_email, clean_code):
            # If user is logged in with this email, keep their account in sync
            if request.user.is_authenticated and request.user.email and request.user.email.strip().lower() == clean_email:
                request.user.is_email_verified = True
                request.user.save(update_fields=["is_email_verified"])

            return Response({"message": "Email verified successfully", "verified": True})
        else:
            return Response({"error": "Invalid or expired OTP code"}, status=400)

    @decorators.action(
        detail=True, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def confirm_pay_at_property(self, request, pk=None):
        """
        Confirms a pending booking with the 'pay at property' option.
        Updates status to 'confirmed' atomically and triggers Celery confirmation task.
        """
        from django.db import transaction
        from .tasks import process_booking_confirmation_task

        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(pk=self.kwargs.get("pk"))

            if not self._is_checkout_authorized(request, booking):
                return Response(
                    {"detail": "You do not have permission to confirm this booking."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            if booking.status not in ["pending", "payment_initiated"]:
                return Response(
                    {"error": "Only pending bookings can be confirmed."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            booking.payment_method = "on_arrival"
            booking.payment_status = "pending"
            booking.status = "confirmed"
            booking.save(update_fields=["payment_method", "payment_status", "status"])

            # Queue confirmation processing, QR generation, and email asynchronously via Celery
            transaction.on_commit(
                lambda: process_booking_confirmation_task.delay(str(booking.id))
            )

        return Response(
            {
                "message": "Booking confirmed with Pay at Property option.",
                "booking_id": booking.id,
            }
        )

    @decorators.action(
        detail=True, methods=["post"], permission_classes=[permissions.AllowAny]
    )
    def initiate_payment(self, request, pk=None):
        """
        Transition a pending booking to 'payment_initiated' and extend expiry by +20 minutes
        (capped at 45 minutes total from creation).
        """
        from django.utils import timezone
        from datetime import timedelta
        from django.db import transaction

        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(pk=self.kwargs.get("pk"))

            if not self._is_checkout_authorized(request, booking):
                return Response(
                    {"detail": "You do not have permission to modify this booking."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            if booking.status not in ["pending", "payment_initiated"]:
                return Response(
                    {"error": f"Booking is '{booking.status}'. Cannot initiate payment."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.now()
            extended_expiry = now + timedelta(minutes=20)
            max_expiry = (booking.created_at or now) + timedelta(minutes=45)
            booking.expires_at = min(extended_expiry, max_expiry)
            booking.status = "payment_initiated"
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
        detail=False, methods=["get", "post"], permission_classes=[permissions.AllowAny]
    )
    def check_availability(self, request):
        """
        Check bed-level availability for a specific room type and date range.
        Returns whether beds are available, available count, and any error message.
        """
        data = request.data if request.method == "POST" else request.query_params
        room_type_id = data.get("room_type_id") or data.get("room_type")
        check_in_str = data.get("check_in")
        check_out_str = data.get("check_out")
        guests_count = int(data.get("guests_count") or data.get("guests") or 1)

        if not room_type_id:
            return Response(
                {"available": False, "error": "room_type_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not check_in_str or not check_out_str:
            return Response(
                {"available": False, "error": "check_in and check_out dates are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from datetime import datetime
        from django.utils import timezone
        from rooms.models import RoomType, Bed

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
            room_type = RoomType.objects.get(id=room_type_id, is_available=True)
        except RoomType.DoesNotExist:
            return Response(
                {"available": False, "error": "Room type not found or is unavailable."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Duplicate reservation check for logged-in user or guest info
        user = request.user if request and request.user.is_authenticated else None
        guest_email = (data.get("guest_email") or data.get("email") or (user.email if user else "")).strip().lower()
        mobile_number = (data.get("mobile_number") or data.get("phone") or (user.phone if user else "")).strip()

        from django.db.models import Q
        dup_query = Q()
        if user:
            dup_query |= Q(user=user)
        if mobile_number:
            dup_query |= Q(mobile_number=mobile_number)
        if guest_email:
            dup_query |= Q(guest_email__iexact=guest_email)

        if dup_query and getattr(room_type, "hostel", None):
            existing_booking = (
                Booking.objects.filter(dup_query, hostel=room_type.hostel)
                .filter(check_in__lt=check_out, check_out__gt=check_in)
                .exclude(status="cancelled")
                .first()
            )
            if existing_booking:
                dup_msg = (
                    f"A booking already exists for this guest at {room_type.hostel.name} "
                    f"during the selected dates ({check_in} to {check_out}). "
                    f"You cannot have multiple active bookings at the same hostel for overlapping dates."
                )
                return Response(
                    {
                        "available": False,
                        "available_beds": 0,
                        "requested_beds": guests_count,
                        "room_type_id": room_type.id,
                        "room_type_name": f"{room_type.get_room_category_display()} - {room_type.get_sharing_type_display()}",
                        "error": dup_msg,
                        "message": dup_msg,
                    },
                    status=status.HTTP_200_OK,
                )

        available_beds = Bed.count_available_beds(room_type, check_in, check_out)
        is_available = available_beds >= guests_count

        return Response(
            {
                "available": is_available,
                "available_beds": available_beds,
                "requested_beds": guests_count,
                "room_type_id": room_type.id,
                "room_type_name": f"{room_type.get_room_category_display()} - {room_type.get_sharing_type_display()}",
                "hold_minutes": 8,
                "hold_seconds": 480,
                "message": (
                    f"{available_beds} bed(s) available for the selected dates."
                    if is_available
                    else f"Sorry, only {available_beds} bed(s) available for selected dates. Fully booked."
                ),
            },
            status=status.HTTP_200_OK,
        )


class HostelInquiryViewSet(viewsets.ModelViewSet):
    queryset = HostelInquiry.objects.all().order_by("-created_at")
    serializer_class = HostelInquirySerializer
    pagination_class = None
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.action == "create":
            return [permissions.AllowAny()]
        return super().get_permissions()

    def perform_create(self, serializer):
        if self.request.user.is_authenticated:
            serializer.save(user=self.request.user)
        else:
            serializer.save()

    def get_queryset(self):
        user = self.request.user
        if user.is_staff:
            return super().get_queryset()
        if user.is_anonymous:
            return super().get_queryset().none()
        return super().get_queryset().filter(hostel__owner=user)
