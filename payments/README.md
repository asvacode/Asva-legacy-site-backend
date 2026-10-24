# Checkout API

Checkout creates an order first, then initializes a payment attempt for it.

## Create an order

`POST /api/payments/orders`

```json
{
  "amount": "125.50",
  "currency": "NGN",
  "purpose": "MEMBERSHIP",
  "idempotency_key": "checkout-123",
  "guest_email": "guest@example.com"
}
```

`guest_email` is required for unauthenticated checkout and is stored on the
order. Authenticated orders use the signed-in user's email and associate the
order with that user. The response includes the UUID `order_id`, which is also
the order reference.

Purposes are `MEMBERSHIP`, `DEV_CENTER_BOOKING`, and `EVENT_TICKET`.

## Initialize a payment

`POST /api/payments/initialize`

```json
{
  "order_id": "the-order-uuid",
  "idempotency_key": "checkout-123-attempt-1",
  "description": "Membership"
}
```

Each distinct payment idempotency key represents one Pay attempt. The
response includes a Paystack `access_code` and provider `reference`. Use that
reference with `POST /api/payments/verify`:

```json
{
  "reference": "the-provider-reference"
}
```

Orders allow five total payment attempts. Failed attempts return the order
to `PENDING` while attempts remain; after the fifth failed attempt the order
becomes `FAILED`. An order may have at most one `PENDING` or `PROCESSING`
payment at a time. The `/api/payments/webhooks` endpoint accepts signed
Paystack callbacks and shares the same idempotent transition handling as
verification.

The migration to this schema intentionally drops the legacy `Payment` table
and its records. Payment claims and their admin workflows are separate and
remain available. Refunds are not implemented in this iteration.
