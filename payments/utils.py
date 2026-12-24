from .models import Payment
from .providers.paystack import translate_paystack_status as _translate_paystack_status


def translate_paystack_status(status: str | None) -> Payment.Status | None:
    return _translate_paystack_status(status)
