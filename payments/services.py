import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.contrib.auth.models import User
from accounts.services import activate_user_profile

from asva_backend.settings import PAYSTACK_SECRET_KEY
import payments.lifecycle as lifecycle
from payments.lifecycle import PaymentError
from .providers import paystack as paystack_adapter
from .providers.base import ProviderError
from .state_machine import (
    OrderStateMachine,
    PaymentStateMachine,
)
from .models import (
    MAX_ORDER_ATTEMPTS,
    Order,
    Payment,
)


class PaystackError(PaymentError):
    """Paystack was unreachable or rejected the request."""

    def __init__(self, message):
        super().__init__(message, status_code=502)



def paystack_initialize(*, email, amount, currency, reference, channels=None, purpose: Order.Purpose):
    try:
        return paystack_adapter.paystack_initialize(
            email=email,
            amount=amount,
            currency=currency,
            reference=reference,
            channels=channels,
            purpose=purpose,
        )
    except ProviderError as exc:
        raise PaystackError(exc.message) from exc


def paystack_verify(reference: str):
    try:
        return paystack_adapter.paystack_verify(reference)
    except ProviderError as exc:
        raise PaystackError(exc.message) from exc


def verify_signature(raw_body: bytes, signature: str) -> bool:
    return paystack_adapter.verify_signature(
        raw_body, signature, secret=PAYSTACK_SECRET_KEY
    )


def _mark_payment_processing(payment: Payment):
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status == Payment.Status.PENDING:
            if order.status == Order.Status.PENDING:
                OrderStateMachine.transition_order(
                    order, Order.Status.PROCESSING, "paystack_initialize"
                )
            if order.status != Order.Status.PROCESSING:
                raise PaymentError(
                    "This order is not available for payment. Cannot mark it for processing", status_code=409
                )
            PaymentStateMachine.transition_payment(
                payment, Payment.Status.PROCESSING, "paystack_initialize"
            )
        elif payment.status != Payment.Status.PROCESSING:
            raise PaymentError(
                "This payment is no longer eligible for initialization.",
                status_code=409,
            )
        return payment

def create_order(
    *,
    user: User | None=None,
    guest_email: str|None=None,
    amount: Decimal,
    currency: str="NGN",
    purpose: Order.Purpose,
    order_idem_key: str,
) -> tuple[Order, bool]:
    order, created = lifecycle.create_order(user, guest_email, amount, currency, purpose, order_idem_key)
    return order, created


def initialize_payment(*, order_id, idempotency_key, description="", channels=None):
    try:
        order = Order.objects.select_related("user").get(pk=order_id)
    except (Order.DoesNotExist, ValueError) as exc:
        raise PaymentError("Order not found.", status_code=404) from exc
    email = order.user.email if order.user_id else order.guest_email
    if not email:
        raise PaymentError("An email address is required to initialize this payment.")

    payment, created = lifecycle._create_payment(
        order_id=order_id,
        payment_idem_key=idempotency_key,
        description=description,
    )
    if payment.paystack_access_code:
        return payment, created
    if payment.status not in {
        Payment.Status.PENDING,
        Payment.Status.PROCESSING,
    }:
        raise PaymentError(
            "This payment is no longer eligible for initialization.",
            status_code=409,
        )

    payment = _mark_payment_processing(payment)
    data, status = paystack_initialize(
        email=email,
        amount=payment.amount,
        currency=payment.currency,
        reference=payment.reference,
        channels=channels,
        purpose=order.purpose
    )
    payment.paystack_access_code = data["access_code"]
    payment.save(update_fields=["paystack_access_code", "updated_at"])
    return payment, created


def apply_provider_result(
    *, reference, provider_data, event_type="verification", event_id=None
):
    provider_result = paystack_adapter.provider_result_from_data(
        provider_data,
        reference=reference,
        event_type=event_type,
        event_id=event_id,
    )
    return lifecycle.apply_provider_result(
        reference=reference,
        provider_result=provider_result,
        event_type=event_type,
        event_id=event_id,
        persist_transaction_id=paystack_adapter.persist_transaction_id,
    )


def verify_payment(reference):
    try:
        provider_result = paystack_adapter.provider.verify(reference)
    except ProviderError as exc:
        raise PaystackError(exc.message) from exc
    print("provider data is: ", provider_result.raw)
    result = lifecycle.apply_provider_result(
        reference=reference,
        provider_result=provider_result,
        event_type="verify",
        persist_transaction_id=paystack_adapter.persist_transaction_id,
    )
    activate_user_profile(result.order) # activates user profile if order was a membership order
    return result


def process_webhook(*, raw_body, signature, payload):
    try:
        provider_result = paystack_adapter.parse_webhook(
            raw_body=raw_body,
            signature=signature,
            payload=payload,
            secret=PAYSTACK_SECRET_KEY,
        )
    except ProviderError as exc:
        raise PaymentError(exc.message, status_code=exc.status_code) from exc
    if provider_result is None:
        return None
    result = lifecycle.apply_provider_result(
        reference=provider_result.reference,
        provider_result=provider_result,
        event_type=provider_result.event_type,
        event_id=provider_result.event_id,
        persist_transaction_id=paystack_adapter.persist_transaction_id,
    )
    activate_user_profile(result.order)
    return result
