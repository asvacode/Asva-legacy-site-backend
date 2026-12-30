from __future__ import annotations

import hashlib
import hmac
import logging
from decimal import Decimal
from typing import Sequence
from urllib.parse import quote

import requests
from asva_backend import settings
from django.utils.dateparse import parse_datetime

from payments.models import Order, Payment
from .base import PaymentProvider, ProviderError, ProviderResult

logger = logging.getLogger(__name__)

PAYSTACK_BASE_URL = "https://api.paystack.co"
PAYSTACK_TIMEOUT = 20


def to_subunit(amount: Decimal) -> int:
    """Convert a Decimal currency amount to its smallest Paystack unit (kobo)."""
    return int((amount * 100).quantize(Decimal("1")))


def _request(method, path, **kwargs):
    """Send an authenticated HTTP request to the Paystack API.

    Raises ``ProviderError`` when Paystack is not configured, the request cannot
    be completed, or the API returns an invalid or unsuccessful response.

    Args:
        method: HTTP method to use (for example, ``"GET"`` or ``"POST"``).
        path: Paystack API path appended to ``PAYSTACK_BASE_URL``.
        **kwargs: Additional arguments passed to ``requests.request``.

    Returns:
        A tuple containing the response ``data`` object and HTTP status code.

    Raises:
        ProviderError: If configuration, network, response, or API validation fails.
    """
    if not settings.PAYSTACK_SECRET_KEY:
        raise ProviderError("Paystack is not configured.")
    try:
        response = requests.request(
            method,
            f"{PAYSTACK_BASE_URL}{path}",
            headers={
                "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
                "Content-Type": "application/json",
            },
            timeout=PAYSTACK_TIMEOUT,
            **kwargs,
        )
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Paystack request failed: %s %s", method, path)
        raise ProviderError("Could not reach Paystack. Try again.") from exc

    if not isinstance(body, dict):
        raise ProviderError("Paystack returned an invalid response.")
    if response.status_code != 200 or not body.get("status"):
        raise ProviderError(body.get("message", "Paystack request failed."))

    return (body.get("data") or {}), response.status_code


def paystack_initialize(
    *, email, amount, currency, reference, channels=None, purpose: Order.Purpose
):
    """Initialize a Paystack transaction and return its payment details."""
    payload = {
        "email": email,
        "amount": to_subunit(amount),
        "currency": currency,
        "reference": reference,
        "subaccount": (
            settings.PAYSTACK_ACCOUNT_CREATION_SUBACCOUNT
            if purpose == Order.Purpose.MEMBERSHIP
            else settings.PAYSTACK_DEV_CENTER_SUBACCOUNT
        ),
    }
    if channels:
        payload["channels"] = channels
    data, status_code = _request(
        "POST", "/transaction/initialize", json=payload
    )
    if not data.get("access_code"):
        raise ProviderError("Paystack response did not include an access code.")
    return data, status_code


def paystack_verify(reference: str):
    return _request("GET", f"/transaction/verify/{quote(reference, safe='')}")


def verify_signature(
    raw_body: bytes, signature: str, *, secret: str | None = None
) -> bool:
    """ Verifies the signature of a paystack webhook"""
    secret_key = settings.PAYSTACK_SECRET_KEY if secret is None else secret
    if not secret_key:
        return False
    expected = hmac.new(
        secret_key.encode("utf-8"), raw_body, hashlib.sha512
    ).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def translate_paystack_status(status: str | None) -> Payment.Status | None:
    match status:
        case "pending" | "ongoing" | "processing" | "queued":
            return Payment.Status.PROCESSING
        case "failed" | "abandoned":
            return Payment.Status.FAILED
        case "reversed":
            return Payment.Status.REVERSED
        case "disputed":
            return Payment.Status.DISPUTED
        case "success":
            return Payment.Status.SUCCEEDED
        case _:
            return None


def provider_result_from_data(
    provider_data: dict[str, object],
    *,
    reference: str,
    event_type: str | None = None,
    event_id: str | None = None,
    checkout_value: str | None = None,
) -> ProviderResult:
    """Build a normalized provider result from Paystack transaction data."""

    provider_reference = provider_data.get("reference") or reference
    if not isinstance(provider_reference, str):
        provider_reference = str(provider_reference)

    raw_amount = provider_data.get("amount")
    amount = None
    if isinstance(raw_amount, (int, float)) and not isinstance(raw_amount, bool):
        amount = Decimal(str(raw_amount)) / Decimal("100")

    raw_currency = provider_data.get("currency")
    currency = raw_currency if isinstance(raw_currency, str) else None
    raw_status = provider_data.get("status")
    status = (
        translate_paystack_status(raw_status)
        if isinstance(raw_status, str)
        else None
    )
    raw_transaction_id = provider_data.get("id")
    transaction_id = (
        str(raw_transaction_id) if raw_transaction_id is not None else None
    )
    raw_paid_at = provider_data.get("paid_at")
    paid_at = (
        parse_datetime(raw_paid_at) if isinstance(raw_paid_at, str) else None
    )

    return ProviderResult(
        reference=provider_reference,
        status=status,
        amount=amount,
        currency=currency,
        transaction_id=transaction_id,
        paid_at=paid_at,
        checkout_value=checkout_value,
        raw=provider_data,
        event_type=event_type,
        event_id=event_id,
    )


def parse_webhook(
    *, raw_body: bytes, signature: str, payload: object, secret: str | None = None
) -> ProviderResult | None:
    if not verify_signature(raw_body, signature, secret=secret):
        raise ProviderError("Invalid webhook signature.", status_code=401)
    if not isinstance(payload, dict):
        raise ProviderError("Invalid Paystack webhook payload.")

    event_type = payload.get("event")
    provider_data = payload.get("data") or {}
    if event_type not in {
        "charge.success",
        "charge.failed",
        "charge.dispute.create",
        "charge.dispute.resolve",
    }:
        return None
    if not isinstance(provider_data, dict):
        raise ProviderError("Invalid Paystack webhook payload.")
    reference = provider_data.get("reference")
    if not event_type or not reference:
        raise ProviderError("Invalid Paystack webhook payload.")

    provider_event_identity = provider_data.get("id") or reference
    event_id = f"paystack:{event_type}:{provider_event_identity}"
    if len(event_id) > 255:
        event_id = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    return provider_result_from_data(
        provider_data,
        reference=reference,
        event_type=event_type,
        event_id=event_id,
    )


def persist_transaction_id(payment: Payment, transaction_id: str) -> None:
    payment.paystack_transaction_id = transaction_id
    payment.save(update_fields=["paystack_transaction_id", "updated_at"])


class PaystackProvider(PaymentProvider):
    def initialize(
        self,
        *,
        email: str,
        amount: Decimal,
        currency: str,
        reference: str,
        channels: Sequence[str] | None = None,
        purpose: str,
    ) -> ProviderResult:
        data, _status_code = paystack_initialize(
            email=email,
            amount=amount,
            currency=currency,
            reference=reference,
            channels=channels,
            purpose=purpose,
        )
        return provider_result_from_data(
            data,
            reference=reference,
            checkout_value=data.get("access_code"),
        )

    def verify(self, reference: str) -> ProviderResult:
        data, _status_code = paystack_verify(reference)
        return provider_result_from_data(data, reference=reference)

    def parse_webhook(
        self, *, raw_body: bytes, signature: str, payload: object
    ) -> ProviderResult | None:
        return parse_webhook(
            raw_body=raw_body, signature=signature, payload=payload
        )


provider = PaystackProvider()
