# Payments decoupling: step 2 concern map

**Scope:** Inventory of current provider and payment-lifecycle responsibilities before code movement.
**Code changes:** None. This map does not authorize or begin the adapter/lifecycle move.

## Baseline test run

- `python manage.py test` could not start because `python` is not installed.
- `venv/bin/python manage.py test` found 19 tests but could not create the configured PostgreSQL test database because `test_asva_site` already exists.
- `venv/bin/python manage.py test --keepdb` reused that database, then failed while applying migrations: the existing test database's `payments_payment` table has no `purpose` column expected by a migration. The test cases did not run.
- No baseline test pass/fail result is available. The database was not dropped or modified to work around the mismatch.
- Source inspection also finds a likely existing assertion failure once tests can run: `test_guest_order_and_payment_initialization` expects the patched `paystack_initialize` call without `purpose`, while `initialize_payment` currently passes `purpose=order.purpose`. This is an inspection finding, not a test result; do not change the test assertion as part of this step.

## Provider-specific responsibilities

| Function/location | Provider concern today | Lifecycle concern today | Separation |
|---|---|---|---|
| `payments.services._paystack_request` | Makes `requests` calls, adds Paystack URL/auth headers, parses JSON and validates Paystack response/error shape. | None. | Move to the Paystack adapter. Keep public wrappers/error translation as needed for compatibility. |
| `payments.services.to_subunit` | Converts the stored major-unit amount to Paystack's minor-unit request amount. | Also used by result application to compare the expected amount. | Keep unit conversion at the provider boundary; lifecycle should compare normalized amounts. |
| `payments.services.paystack_initialize` | Builds the Paystack initialization request, chooses a Paystack subaccount by order purpose, calls the API, returns Paystack `data` and HTTP status. | None directly. | Adapter responsibility. Initialization output needs a normalized checkout/session value while preserving the existing API `access_code`. |
| `payments.services.paystack_verify` | Quotes the reference into a Paystack URL and calls the verification endpoint. | None directly. | Adapter responsibility. |
| `payments.services.verify_signature` | Verifies the Paystack HMAC-SHA512 webhook signature using the configured secret. | None. | Adapter responsibility. |
| `payments.utils.translate_paystack_status` | Maps Paystack strings (`success`, `ongoing`, `abandoned`, etc.) to internal `Payment.Status`. | None. | Move status translation into the adapter; pass an internal status or an explicit unknown status to lifecycle. |
| `payments.services.initialize_payment` | Calls initialization and reads Paystack's `access_code`. | Creates/idempotently retrieves a payment, checks order/payment eligibility, marks both processing, and writes the returned access code. | Mixed but separable: lifecycle retains creation, idempotency and transitions; adapter initializes/translates the result. Provider metadata persistence must account for the Paystack-named model field noted below. |
| `payments.services.verify_payment` | Calls Paystack verification and receives raw provider data. | Applies the result and then invokes `activate_user_profile`. | Separable: adapter returns `ProviderResult`, lifecycle applies it. Keep the existing account-service call in this function for this step. |
| `payments.services.process_webhook` | Verifies signature; validates the Paystack envelope; filters Paystack event names; translates dispute events/resolutions; derives the Paystack event identity. | Applies the result with event idempotency and invokes `activate_user_profile`. | Separable: adapter verifies/parses/translates into normalized result plus opaque event identity/type; lifecycle deduplicates and applies it. Keep the existing account-service call here for this step. |

`initialize_payment`, `verify_payment`, and `process_webhook` are the only current functions that span provider I/O/parsing and lifecycle work. Their responsibilities divide at the provider-result boundary; no inseparable mixed concern was found.

## Payment/order lifecycle reads and writes

| Function/location | Lifecycle data accessed or changed |
|---|---|
| `payments.services.create_order` | Creates `Order`; stores and checks its idempotency key and validates matching fields on a key retry. |
| `payments.services._create_payment` | Reads order status/retry count and in-flight payment statuses; checks/retrieves the payment idempotency key; creates a pending `Payment`; increments `Order.retry_count`. |
| `payments.services._mark_payment_processing` | Reads payment/order statuses and transitions eligible pending records to processing. The transition event labels currently include `paystack_initialize`. |
| `payments.services.initialize_payment` | Coordinates order/payment lifecycle; reuses an existing payment by idempotency key; reads status and writes provider initialization metadata. |
| `payments.services._recalculate_order` | Reads all payment statuses/amounts and retry count; derives order status and its `paid_at`; transitions the order. |
| `payments.services.apply_provider_result` | Reads payment by reference/status; deduplicates `ProcessedProviderEvent`; validates reference/amount/currency; writes transaction ID and `paid_at`; transitions payment and recalculates its order. It currently consumes raw Paystack dictionary keys, translates Paystack status strings, expects provider amount in subunits, and parses the provider timestamp. These are the key parsing details to remove from lifecycle by accepting a normalized result. |
| `payments.state_machine.OrderStateMachine.transition_order` | Enforces order status transitions and writes `Order.status`, `updated_at`, and first `paid_at`. |
| `payments.state_machine.PaymentStateMachine.transition_payment` | Enforces payment status transitions and writes `Payment.status`, `updated_at`, and first `paid_at`. |
| `payments.state_machine._record_rejection` | Records rejected lifecycle transitions. |
| `payments.views.CreateOrderView.post` | Calls order creation and returns order ID/reference/status. |
| `payments.views.InitiatePaystackPayment.post` | Calls initialization and returns payment/order IDs, reference, access code, and payment status. |
| `payments.views.VerifyPaystackPayment.post` | Reads payment status for the succeeded-payment short circuit, then calls verification and returns status/order ID. |
| `payments.views.PaystackWebhooks.post` | Passes the raw request body, signature header, and decoded request data to webhook handling; returns the existing `{ "status": "ok" }` response on success. |
| `payments.views.RetrieveOrderView` / `payments.serializers.OrderDetailSerializer` | Reads and serializes order status, retry count, and `paid_at`. |

`PaymentClaim` status changes in `CreatePaymentClaimView`, `AdminConfirmPaymentView`, `AdminRejectPaymentView`, and `PaymentClaimAdmin` are a separate deprecated manual-claim flow, not provider payment lifecycle. Leave those endpoints/admin operations unchanged. `PaymentClaimCreateSerializer` also reads an account profile but does not participate in Paystack or `Payment`/`Order` state transitions.

## Boundary proposal for the next implementation phase

- `payments.providers.base`: provider interface, `ProviderError`, and a normalized `ProviderResult`. Use internal payment status (or `None` for an unmapped status), stored-unit `Decimal` amount, currency, reference, opaque transaction ID, parsed `datetime | None` paid time, and opaque raw data if compatibility/diagnostics require it. Initialization also needs a provider-neutral checkout/session value so the existing response's `access_code` can remain unchanged.
- `payments.providers.paystack`: owns Paystack settings/secrets, URL/HTTP handling, JSON shape validation, amount-unit conversion, status/timestamp parsing, dispute event mapping, signature verification, and event identity derivation.
- `payments.lifecycle` (or a split of `services.py`): owns order/payment creation, idempotency, eligibility, event deduplication, transitions, amount/currency comparison, and order recalculation. It accepts normalized results and must not inspect provider JSON keys, request formats, or status strings.
- Keep `payments.services` as a facade during migration so existing view/test imports continue to resolve. Leave `activate_user_profile` calls in `verify_payment` and `process_webhook` at their current payments-service call sites in this step; moving the accounts dependency is step 3's work per scope.

### Existing provider-named persistence fields

The current model has `Payment.paystack_access_code` and `Payment.paystack_transaction_id`, and the public initialization response exposes `access_code`. Models/fields and response shape are explicitly out of scope. The next phase must preserve both values without making lifecycle code inspect Paystack payloads or mention Paystack-specific names. Keep their mapping/persistence at the provider boundary (with transactionality aligned to lifecycle application); expose the checkout value through a neutral adapter result so the facade can preserve the response. No schema change is needed for this boundary.

## Other observed behavior to preserve or track

- Successful verification short-circuits in the view without making another provider call.
- Duplicate webhook event IDs return the current payment without applying a second transition.
- Initialization repeats with the same idempotency key return the same payment and do not increment the retry count again.
- Webhook dispute-resolution events map `merchant-accepted` to `reversed`; other resolution values map to `success`.
- Order/payment state transitions, failed-attempt counting, and paid timestamps are handled by lifecycle/state-machine code and should stay there.
- No behavior change is proposed here. Baseline behavior could not be exercised because the configured existing test database is inconsistent with the migration state.

## Separation result

No mixed function was found that cannot be separated cleanly at a provider-result boundary. The primary implementation constraint is preserving the old Paystack-named metadata fields while ensuring lifecycle code itself stays provider-neutral. No implementation commits were made; code movement is intentionally not started.
