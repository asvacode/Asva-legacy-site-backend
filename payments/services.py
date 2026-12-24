import logging
import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime
from django.contrib.auth.models import User
from accounts.services import activate_user_profile

from asva_backend.settings import PAYSTACK_SECRET_KEY
from .providers import paystack as paystack_adapter
from .providers.base import ProviderError
from .state_machine import (
    OrderStateMachine,
    PaymentStateMachine,
    _record_rejection,
)
from .models import (
    MAX_ORDER_ATTEMPTS,
    Order,
    Payment,
    ProcessedProviderEvent,
)
from .utils import translate_paystack_status

logger = logging.getLogger(__name__)


class PaymentError(Exception):
    """Base error for payment problems. Views map status_code to the response."""

    def __init__(self, /, message, *, status_code=400, code: str|None=None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code=code


class PaystackError(PaymentError):
    """Paystack was unreachable or rejected the request."""

    def __init__(self, message):
        super().__init__(message, status_code=502)


def to_subunit(amount: Decimal) -> int:
    return paystack_adapter.to_subunit(amount)


def _paystack_request(method, path, **kwargs):
    try:
        return paystack_adapter._request(method, path, **kwargs)
    except ProviderError as exc:
        raise PaystackError(exc.message) from exc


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

def create_order(
    *,
    user: User | None=None,
    guest_email: str|None=None,
    amount: Decimal,
    currency: str="NGN",
    purpose: Order.Purpose,
    order_idem_key: str,
) -> tuple[Order, bool]:
    guest_email = (guest_email or "").strip().lower()
    currency = (currency or "NGN").upper()
    try:
        with transaction.atomic():
            order = Order.objects.create(
                user=user,
                guest_email=guest_email,
                amount=amount,
                currency=currency,
                purpose=purpose,
                idempotency_key=order_idem_key,
            )
        return order, True
    # some constraint has failed
    except IntegrityError:
        try:
            # check if the order already exists in the database
          order = Order.objects.get(idempotency_key=order_idem_key)
        except Order.DoesNotExist:
            raise PaymentError("Integrity Error when creating order", status_code=409)
        if (
            order.user_id != getattr(user, "id", None)
            or order.guest_email != guest_email
            or order.amount != amount
            or order.currency != currency
            or order.purpose != purpose
        ):
            raise PaymentError("Idempotency key already in use.", status_code=409, code="KEY_CONFLICT")
        return order, False


def _create_payment(*, order_id: str, payment_idem_key: str, description: str)->tuple[Payment, bool]:
    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)
            existing_payment = Payment.objects.filter(
                idempotency_key=payment_idem_key
            ).first()
            if existing_payment:
                # returns an existing payment, throws an error if th payment returned belongs to another order
                if existing_payment.order_id != order.pk:
                    raise PaymentError(
                        "Idempotency key already in use for another Order.", status_code=409, code="KEY_CONFLICT"
                    )
                return existing_payment, False

            if order.status != Order.Status.PENDING:
                raise PaymentError(
                    "This Order is ineligible for payments",
                    status_code=409,
                    code="INELIGIBLE"
                )
            if order.retry_count >= MAX_ORDER_ATTEMPTS:
                raise PaymentError(
                    "The max retry attempts for this order has been reached",
                    status_code=409,
                    code="EXHAUSTED"
                )
            if order.payments.filter(
                status__in=[
                    Payment.Status.PENDING,
                    Payment.Status.PROCESSING,
                ]
            ).exists():
                raise PaymentError(
                    "The payment is currently being processed", status_code=409, code="IN_FLIGHT"
                )

            payment = Payment.objects.create(
                order=order,
                amount=order.amount,
                currency=order.currency,
                status=Payment.Status.PENDING,
                idempotency_key=payment_idem_key,
                reference=uuid.uuid4().hex,
                description=description,
            )
            order.retry_count += 1
            order.save(update_fields=["retry_count", "updated_at"])
        return payment, True
    except Order.DoesNotExist as exc:
        raise PaymentError("Order not found.", status_code=404) from exc
    except IntegrityError as exc:
        try:
            payment = Payment.objects.get(idempotency_key=payment_idem_key)
        except Payment.DoesNotExist:
            raise PaymentError(
                "Integrity Error when creating payment", status_code=409
            ) from exc
        if payment.order_id != order_id:
            raise PaymentError("Idempotency key already in use.", status_code=409)
        return payment, False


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


def initialize_payment(*, order_id, idempotency_key, description="", channels=None):
    try:
        order = Order.objects.select_related("user").get(pk=order_id)
    except (Order.DoesNotExist, ValueError) as exc:
        raise PaymentError("Order not found.", status_code=404) from exc
    email = order.user.email if order.user_id else order.guest_email
    if not email:
        raise PaymentError("An email address is required to initialize this payment.")

    payment, created = _create_payment(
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


def _recalculate_order(order: Order):
    order.refresh_from_db()
    payments = list(order.payments.values_list("status", "amount"))
    collected = sum(
        (
            amount
            for state, amount in payments
            if state
            in {
                Payment.Status.SUCCEEDED,
                Payment.Status.DISPUTED,
                Payment.Status.REVERSED,
            }
        ),
        Decimal("0.00"),
    )
    reversed_amount = sum(
        (
            amount
            for state, amount in payments
            if state == Payment.Status.REVERSED
        ),
        Decimal("0.00"),
    )
    if reversed_amount >= order.amount:
        target = Order.Status.REFUNDED
    elif collected >= order.amount:
        target = Order.Status.SUCCEEDED
    elif any(
        state in (Payment.Status.PENDING, Payment.Status.PROCESSING)
        for state, _amount in payments
    ):
        target = Order.Status.PROCESSING
    elif order.retry_count >= MAX_ORDER_ATTEMPTS:
        target = Order.Status.FAILED
    else:
        target = Order.Status.PENDING

    paid_at = None
    if target == Order.Status.SUCCEEDED:
        paid_at = (
            order.payments.filter(status=Payment.Status.SUCCEEDED)
            .order_by("paid_at")
            .values_list("paid_at", flat=True)
            .first()
        )
    OrderStateMachine.transition_order(
        order,
        target,
        f"transactions_derived:{target.lower()}",
        paid_at=paid_at,
    )
    return order


def apply_provider_result(
    *, reference, provider_data, event_type="verification", event_id=None
):
    with transaction.atomic():
        try:
            payment = (
                Payment.objects.select_for_update()
                .select_related("order")
                .get(reference=reference)
            )
        except Payment.DoesNotExist as exc:
            raise PaymentError(
                "Unknown payment reference.", status_code=404
            ) from exc

        if event_id:
            try:
                with transaction.atomic():
                    ProcessedProviderEvent.objects.create(
                        event_id=event_id,
                        event_type=event_type,
                        payment=payment,
                    )
            except IntegrityError:
                return payment

        remote_reference = provider_data.get("reference")
        if remote_reference and remote_reference != payment.reference:
            _record_rejection(
                "payment",
                payment.pk,
                payment.status,
                f"{event_type}:reference_mismatch",
            )
            return payment

        target = translate_paystack_status(provider_data.get("status"))
        if target is None:
            _record_rejection(
                "payment",
                payment.pk,
                payment.status,
                f"{event_type}:unknown_status",
            )
            return payment

        if target == Payment.Status.SUCCEEDED and (
            provider_data.get("amount") != to_subunit(payment.amount)
            or (provider_data.get("currency") or "").upper() != payment.currency.upper()
        ):
            logger.error(
                "Payment mismatch for %s: expected %s %s, got %s %s",
                payment.reference,
                to_subunit(payment.amount),
                payment.currency,
                provider_data.get("amount"),
                provider_data.get("currency"),
            )
            raise PaymentError("Payment amount or currency mismatch.", status_code=409)

        provider_transaction_id = provider_data.get("id")
        if provider_transaction_id is not None:
            payment.paystack_transaction_id = str(provider_transaction_id)
            payment.save(update_fields=["paystack_transaction_id", "updated_at"])
        if target == Payment.Status.SUCCEEDED and isinstance(
            provider_data.get("paid_at"), str
        ):
            paid_at = parse_datetime(provider_data["paid_at"])
            if paid_at:
                payment.paid_at = paid_at
                payment.save(update_fields=["paid_at", "updated_at"])

        changed = PaymentStateMachine.transition_payment(
            payment, target, event_type
        )
        if changed and target in {
            Payment.Status.SUCCEEDED,
            Payment.Status.FAILED,
            Payment.Status.CANCELLED,
            Payment.Status.REVERSED,
            Payment.Status.DISPUTED,
        }:
            order = Order.objects.select_for_update().get(pk=payment.order_id)
            _recalculate_order(order)
        return payment


def verify_payment(reference):
    provider_data, status_code = paystack_verify(reference)
    print("provider data is: ", provider_data)
    result=  apply_provider_result(
        reference=reference,
        provider_data=provider_data,
        event_type="verify",
    )
    activate_user_profile(result.order) # activates user profile if order was a membership order
    return result


def process_webhook(*, raw_body, signature, payload):
    try:
        webhook = paystack_adapter.parse_webhook(
            raw_body=raw_body,
            signature=signature,
            payload=payload,
            secret=PAYSTACK_SECRET_KEY,
        )
    except ProviderError as exc:
        raise PaymentError(exc.message, status_code=exc.status_code) from exc
    if webhook is None:
        return None
    result = apply_provider_result(
        reference=webhook.reference,
        provider_data=webhook.provider_data,
        event_type=webhook.event_type,
        event_id=webhook.event_id,
    )
    activate_user_profile(result.order)
    return result
