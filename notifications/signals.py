from django.db import transaction
from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver
from bookings.models import Booking
from hotels.models import HotelBooking
from vacanationrentals.models import VacationRentalBooking
from orders.models import Order
from hostels.models import Hostel
from .services import NotificationService
from .models import Notification, BroadcastNotification, VendorNotification
from accounts.models import User

# Simple in-memory state tracking to detect status transitions
booking_original_state = {}
order_original_state = {}
hostel_original_state = {}


def _resolve_booking_guest_user(booking):
    """Return booking.user or match the guest User by guest_details email/phone."""
    if getattr(booking, "user", None):
        return booking.user
    guest = getattr(booking, "guest_details", None)
    if not guest:
        return None
    email = (getattr(guest, "guest_email", "") or "").strip()
    if email:
        matched = User.objects.filter(email__iexact=email).first()
        if matched:
            return matched
    phone = (getattr(guest, "mobile_number", "") or "").strip()
    if phone:
        return User.objects.filter(phone=phone).first()
    return None


@receiver(pre_save, sender=Booking)
def track_booking_state(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_instance = Booking.objects.get(pk=instance.pk)
            booking_original_state[instance.pk] = old_instance.status
        except Booking.DoesNotExist:
            booking_original_state[instance.pk] = None


@receiver(post_save, sender=Booking)
def notify_booking_changes(sender, instance, created, **kwargs):
    if created:
        # Notify Owner
        NotificationService.create_notification(
            user=instance.hostel.owner,
            title="New Booking Received",
            message=f"New booking from {instance.guest_name or 'a guest'} for {instance.hostel.name}.",
            notif_type=Notification.NotificationType.BOOKING,
            related_id=instance.id,
        )
        # Notify User
        if instance.user:
            NotificationService.create_notification(
                user=instance.user,
                title="Booking Placed",
                message=f"Your booking for {instance.hostel.name} has been placed.",
                notif_type=Notification.NotificationType.BOOKING,
                related_id=instance.id,
            )
    else:
        old_status = booking_original_state.get(instance.pk)
        if old_status and old_status != instance.status:
            if instance.user:
                NotificationService.create_notification(
                    user=instance.user,
                    title="Booking Status Update",
                    message=f"Your booking at {instance.hostel.name} is now {instance.status}.",
                    notif_type=Notification.NotificationType.BOOKING,
                    related_id=instance.id,
                )
        booking_original_state.pop(instance.pk, None)


@receiver(pre_save, sender=Order)
def track_order_state(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_instance = Order.objects.get(pk=instance.pk)
            order_original_state[instance.pk] = old_instance.status
        except Order.DoesNotExist:
            pass


@receiver(post_save, sender=Order)
def notify_order_changes(sender, instance, created, **kwargs):
    if created:
        from orders.tasks import process_order_creation_task
        transaction.on_commit(lambda: process_order_creation_task.delay(instance.id))
    else:
        old_status = order_original_state.get(instance.pk)
        if old_status and old_status != instance.status:
            from orders.tasks import process_order_status_update_task
            transaction.on_commit(
                lambda: process_order_status_update_task.delay(instance.id, old_status, instance.status)
            )
        order_original_state.pop(instance.pk, None)


@receiver(pre_save, sender=Hostel)
def track_hostel_state(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_hostel = Hostel.objects.get(pk=instance.pk)
            hostel_original_state[instance.pk] = old_hostel.is_approved
        except Hostel.DoesNotExist:
            pass


@receiver(post_save, sender=Hostel)
def notify_hostel_approval(sender, instance, created, **kwargs):
    if not created:
        old_approval = hostel_original_state.get(instance.pk)
        if old_approval is False and instance.is_approved is True:
            NotificationService.create_notification(
                user=instance.owner,
                title="Hostel Approved!",
                message=f"Your hostel '{instance.name}' has been approved and is now live.",
                notif_type=Notification.NotificationType.HOSTEL,
                related_id=instance.id,
            )
        hostel_original_state.pop(instance.pk, None)


@receiver(post_save, sender=BroadcastNotification)
def process_broadcast_notification(sender, instance, created, **kwargs):
    if created and not instance.is_processed:
        # Create a SYSTEM notification for all active users
        users = User.objects.filter(is_active=True)
        notifications_to_create = []
        for user in users:
            notifications_to_create.append(
                Notification(
                    user=user,
                    title=instance.title,
                    message=instance.message,
                    notification_type=Notification.NotificationType.SYSTEM,
                    related_object_id=instance.link if instance.link else "broadcast",
                )
            )

        # Bulk create for efficiency
        if notifications_to_create:
            Notification.objects.bulk_create(notifications_to_create, batch_size=500)

        # Broadcast FCM push to all registered active devices
        try:
            from .models import FCMDevice
            from .firebase import send_fcm_multicast
            all_tokens = list(
                FCMDevice.objects.filter(is_active=True).values_list('registration_token', flat=True)
            )
            if all_tokens:
                for i in range(0, len(all_tokens), 500):
                    batch_tokens = all_tokens[i:i + 500]
                    send_fcm_multicast(
                        tokens=batch_tokens,
                        title=instance.title,
                        body=instance.message,
                        data={
                            'notification_type': 'system',
                            'related_id': instance.link if instance.link else 'broadcast',
                        },
                        click_action=instance.link or '/notification'
                    )
        except Exception:
            pass

        instance.is_processed = True
        instance.save(update_fields=["is_processed"])


# ── Hotel Booking Notifications (Owner & Guest) ──────────────────────────────
hotel_booking_original_state = {}


@receiver(pre_save, sender=HotelBooking)
def track_hotel_booking_state(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_instance = HotelBooking.objects.get(pk=instance.pk)
            hotel_booking_original_state[instance.pk] = old_instance.status
        except HotelBooking.DoesNotExist:
            hotel_booking_original_state[instance.pk] = None


@receiver(post_save, sender=HotelBooking)
def notify_hotel_booking_changes(sender, instance, created, **kwargs):
    owner_user = instance.owner or getattr(instance.hotel, "owner", None)
    guest_user = _resolve_booking_guest_user(instance)
    if created:
        if owner_user:
            NotificationService.create_notification(
                user=owner_user,
                title="New Hotel Booking",
                message=f"New reservation ({instance.booking_reference}) at {instance.hotel.name}.",
                notif_type=Notification.NotificationType.BOOKING,
                related_id=instance.id,
                click_action="/hotelbooking",
            )
        if guest_user:
            NotificationService.create_notification(
                user=guest_user,
                title="Hotel Booking Placed",
                message=f"Your booking ({instance.booking_reference}) at {instance.hotel.name} has been placed.",
                notif_type=Notification.NotificationType.BOOKING,
                related_id=instance.id,
                click_action="/guest/bookings",
            )
    else:
        old_status = hotel_booking_original_state.get(instance.pk)
        if old_status and old_status != instance.status:
            if guest_user:
                NotificationService.create_notification(
                    user=guest_user,
                    title="Hotel Booking Update",
                    message=f"Your booking ({instance.booking_reference}) at {instance.hotel.name} is now {instance.get_status_display()}.",
                    notif_type=Notification.NotificationType.BOOKING,
                    related_id=instance.id,
                    click_action="/guest/bookings",
                )
            if instance.status == HotelBooking.BookingStatus.CANCELLED and owner_user:
                NotificationService.create_notification(
                    user=owner_user,
                    title="Hotel Booking Cancelled",
                    message=f"Reservation ({instance.booking_reference}) at {instance.hotel.name} was cancelled.",
                    notif_type=Notification.NotificationType.BOOKING,
                    related_id=instance.id,
                    click_action="/hotelbooking",
                )
        hotel_booking_original_state.pop(instance.pk, None)


# ── Vacation Rental Booking Notifications (Owner & Guest) ────────────────────
vacation_booking_original_state = {}


@receiver(pre_save, sender=VacationRentalBooking)
def track_vacation_booking_state(sender, instance, **kwargs):
    if instance.pk:
        try:
            old_instance = VacationRentalBooking.objects.get(pk=instance.pk)
            vacation_booking_original_state[instance.pk] = old_instance.status
        except VacationRentalBooking.DoesNotExist:
            vacation_booking_original_state[instance.pk] = None


@receiver(post_save, sender=VacationRentalBooking)
def notify_vacation_booking_changes(sender, instance, created, **kwargs):
    owner_user = instance.owner or instance.host or getattr(instance.rental, "host", None)
    guest_user = _resolve_booking_guest_user(instance)
    if created:
        if owner_user:
            NotificationService.create_notification(
                user=owner_user,
                title="New Vacation Booking",
                message=f"New reservation ({instance.booking_reference}) for {instance.rental.title}.",
                notif_type=Notification.NotificationType.BOOKING,
                related_id=instance.id,
                click_action="/vacationbooking",
            )
        if guest_user:
            NotificationService.create_notification(
                user=guest_user,
                title="Vacation Booking Placed",
                message=f"Your booking ({instance.booking_reference}) for {instance.rental.title} has been placed.",
                notif_type=Notification.NotificationType.BOOKING,
                related_id=instance.id,
                click_action="/guest/bookings",
            )
    else:
        old_status = vacation_booking_original_state.get(instance.pk)
        if old_status and old_status != instance.status:
            if guest_user:
                NotificationService.create_notification(
                    user=guest_user,
                    title="Vacation Booking Update",
                    message=f"Your booking ({instance.booking_reference}) for {instance.rental.title} is now {instance.get_status_display()}.",
                    notif_type=Notification.NotificationType.BOOKING,
                    related_id=instance.id,
                    click_action="/guest/bookings",
                )
            if instance.status == VacationRentalBooking.BookingStatus.CANCELLED and owner_user:
                NotificationService.create_notification(
                    user=owner_user,
                    title="Vacation Booking Cancelled",
                    message=f"Reservation ({instance.booking_reference}) for {instance.rental.title} was cancelled.",
                    notif_type=Notification.NotificationType.BOOKING,
                    related_id=instance.id,
                    click_action="/vacationbooking",
                )
        vacation_booking_original_state.pop(instance.pk, None)
