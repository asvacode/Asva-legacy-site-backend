from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol, Sequence

from payments.models import Payment


class ProviderError(Exception):
    def __init__(self, message: str, *, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ProviderResult:
    reference: str
    status: Payment.Status | None = None
    amount: Decimal | None = None
    currency: str | None = None
    transaction_id: str | None = None
    paid_at: datetime | None = None
    checkout_value: str | None = None
    raw: object | None = None
    event_type: str | None = None
    event_id: str | None = None


class PaymentProvider(Protocol):
    def initialize(
        self,
        *,
        email: str,
        amount: Decimal,
        currency: str,
        reference: str,
        channels: Sequence[str] | None = None,
        purpose: str,
    ) -> ProviderResult: ...

    def verify(self, reference: str) -> ProviderResult: ...

    def parse_webhook(
        self, *, raw_body: bytes, signature: str, payload: object
    ) -> ProviderResult | None: ...
