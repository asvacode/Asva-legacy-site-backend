# NOT VERIFIED BY TESTS

# Payments decoupling: step 2 report

## Checkpoint 1 (2a) and Checkpoint 2 (2b)

**Status:** Checkpoints 1 (2a), 2 (2b), and 3 (2c) are complete. Stopped here pending approval; 2d has not started.

### Commits made

- `2a: Add provider boundary types`
  - `payments/providers/base.py` — provider protocol, error type, and normalized result.
  - `docs/payments-decoupling/step-2-report.md` — checkpoint report.
- `2b: Extract Paystack adapter`
  - `payments/providers/paystack.py` — Paystack HTTP, response handling, status translation, and webhook parsing.
  - `payments/services.py` — compatibility wrappers and delegation to the adapter.
  - `payments/utils.py` — compatibility import for status translation.
  - `docs/payments-decoupling/step-2-report.md` — checkpoint report.
- `2c: Apply normalized provider results`
  - `payments/lifecycle.py` — normalized lifecycle result application and order recalculation.
  - `payments/providers/paystack.py` — translation of verification/webhook data into `ProviderResult` and provider metadata persistence.
  - `payments/services.py` — legacy facade conversion and delegation of verify/webhook results to lifecycle.
  - `docs/payments-decoupling/step-2-report.md` — checkpoint report.

### Symbols moved in 2b

- Request handling moved from `services._paystack_request` into `providers.paystack._request`; the old service function remains as a wrapper.
- `to_subunit` logic moved from `services.to_subunit` into `providers.paystack.to_subunit`; the old service function remains as a wrapper.
- Initialization payload construction, subaccount selection, HTTP call, and access-code validation moved from `services.paystack_initialize` into `providers.paystack.paystack_initialize`; the old service function remains as a wrapper.
- Verification URL quoting and HTTP call moved from `services.paystack_verify` into `providers.paystack.paystack_verify`; the old service function remains as a wrapper.
- Signature HMAC verification moved from `services.verify_signature` into `providers.paystack.verify_signature`; the old service function remains as a wrapper.
- Paystack status mapping moved from `utils.translate_paystack_status` into `providers.paystack.translate_paystack_status`; `utils` still exports the original name.
- Webhook signature and envelope validation, event filtering, and event-ID construction moved from `services.process_webhook` into `providers.paystack.parse_webhook`. The dispute-event status override that was moved there in 2b was removed per the user's explicit direction before 2c. `services.process_webhook` remains the facade that calls lifecycle application and retains the existing `activate_user_profile` call.

### Normalized lifecycle in 2c

- The core `apply_provider_result` implementation and order recalculation now live in `payments.lifecycle`; the compatibility function in `services.py` keeps its old signature and converts its legacy payload through the adapter.
- Verification and webhook paths now supply `ProviderResult` to `lifecycle.apply_provider_result`. The lifecycle consumes only normalized reference/status/amount/currency/transaction ID/paid time and opaque event metadata.
- Transaction-ID persistence remains in the adapter callback so lifecycle does not mention the unchanged `paystack_transaction_id` model field.
- `PaymentError` is defined in `lifecycle.py` and re-exported by `services.py`, preserving existing imports and view catches.

### Static checks

- `venv/bin/python -m py_compile payments/providers/base.py payments/providers/paystack.py payments/lifecycle.py payments/services.py payments/utils.py payments/tests.py` — exit 0; no output.
- Grep found no `requests`, `httpx`, or Paystack-specific names in `payments/lifecycle.py`.
- Grep of `payments/` found Paystack HTTP usage only in `payments/providers/paystack.py`. The `PAYSTACK_SECRET_KEY` alias remains in `services.py` because an existing test patches `payments.services.PAYSTACK_SECRET_KEY`; HMAC and HTTP behavior live in the adapter.
- Grep of `payments/providers/` found no imports from `accounts/`; `requests` is imported only by `providers/paystack.py`.
- Grep confirmed old public service names remain referenced/defined: `to_subunit`, `_paystack_request`, `paystack_initialize`, `paystack_verify`, `verify_signature`, `initialize_payment`, `apply_provider_result`, `verify_payment`, and `process_webhook`. `utils.translate_paystack_status` remains importable.
- Grep for `_recalculate_order` found no remaining references; its implementation now lives as `lifecycle.recalculate_order`.
- `VerifyPaystackPayment.post` still short-circuits already-succeeded payments before calling verification. The lifecycle event-ID duplicate check still returns the existing payment before applying another transition.
- `git diff --check` — exit 0; no whitespace errors.
- No tests, Django management commands, database commands, or package installs were run.

## Behavior I believe is preserved and why

- Existing view/test imports and public service function signatures remain available; current tests still patch the same service-level initialization and secret names.
- The adapter retains the existing URL, headers, timeout, request payload, response validation, status mappings, signature algorithm, webhook event filter, event-ID generation, and error messages/status codes, except for the explicitly approved dispute-event change listed below.
- Verification and webhook state application now consume normalized provider results rather than raw provider data.
- The result type holds normalized stored-unit `Decimal` amounts, internal `Payment.Status` values, parsed timestamps, and opaque provider metadata. Optional `event_type` and `event_id` fields let a future adapter carry webhook deduplication metadata without lifecycle code interpreting provider payloads.
- The provider protocol defines initialization, verification, and webhook parsing operations; it does not introduce routes, model changes, or account imports.

## Suspected bugs or stale tests

- `test_guest_order_and_payment_initialization` currently asserts that `paystack_initialize` was called without `purpose`, while `initialize_payment` passes `purpose=order.purpose`. This appears to be a stale test expectation. It was not changed and could not be confirmed by running the suite.
- The baseline suite remains unverified: the prior attempt found an existing `test_asva_site` database and `--keepdb` then failed during migrations because that database's `payments_payment` table lacks the expected `purpose` column. No tests ran.
- A pre-existing edit to `providers/paystack.py` removed the webhook dispute-event status override. Per the user's explicit direction, that edit is kept; this is a deliberate behavior change from the original mapping (dispute-create no longer forces `DISPUTED`, and dispute-resolve no longer derives its status from the resolution). It is not a behavior-preserving part of the refactor.

## Separation notes

- No inseparable mixed concern was identified in the map. The next phase can normalize provider responses before passing them to lifecycle code.
- The existing `Payment.paystack_access_code` and `Payment.paystack_transaction_id` fields must remain unchanged. Their persistence mapping will need to stay outside provider-neutral lifecycle code.
- `services.PAYSTACK_SECRET_KEY` remains as a compatibility alias solely for the existing test patch path; the adapter owns outbound HTTP credentials and performs signature verification.
- `activate_user_profile` remains in its existing `verify_payment` and `process_webhook` call sites; no code under `accounts/` was changed.
