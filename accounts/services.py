from django.contrib.auth import get_user_model
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import transaction

from accounts.models import UserProfile
from payments.models import Order

User = get_user_model()


def activate_user_profile(order: Order) -> bool:
    """Activate the user profile for a succeeded membership order."""
    if order.purpose != Order.Purpose.MEMBERSHIP:
        return False

    if order.status != Order.Status.SUCCEEDED:
        return False

    user = order.user
    if user is None:
        if not order.guest_email:
            return False
        try:
            user = User.objects.get(email__iexact=order.guest_email.strip())
        except (ObjectDoesNotExist, MultipleObjectsReturned):
            return False

    with transaction.atomic():
        try:
            profile = UserProfile.objects.select_for_update().get(user=user)
        except ObjectDoesNotExist:
            return False

        if profile.is_active:
            return True

        profile.is_active = True
        profile.save(update_fields=["is_active"])

    return True