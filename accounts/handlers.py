from payments.models import Order, Payment
from payments.providers.base import ProviderResult

from .services import activate_user_profile


def handle_membership_payment(
    order: Order, payment: Payment, result: ProviderResult
) -> None:
    activate_user_profile(order)