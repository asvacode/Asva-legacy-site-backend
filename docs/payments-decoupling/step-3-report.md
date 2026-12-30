# Step 3: Payment Handler Registry

> **NOT VERIFIED BY TESTS**

## Checkpoint 1: Registry Only

Checkpoint 1 was not committed separately. It added `payments/registry.py`; no call sites or account handlers were changed.

## Checkpoint 2: Dispatch Wired, No Membership Handler

`mark_payment_succeeded` now dispatches handlers for `payment.order.purpose`, and both verification and webhook processing call it after `lifecycle.apply_provider_result` returns. The membership handler is not registered yet, so membership activation is temporarily absent until checkpoint 3.

### Static Checks

- `venv/bin/python -m py_compile payments/registry.py payments/lifecycle.py payments/services.py`: passed on current file contents (no output).
- Workspace grep for `from accounts|import accounts` under `payments/`: finds only `payments/serializers.py`, within the deprecated `PaymentClaimCreateSerializer`. It is intentionally untouched per the constraint; therefore the global dependency-direction check cannot pass without relaxing that constraint.
- Workspace grep for `activate_user_profile` under `payments/`: no matches.
- Handler reachability from `AppConfig.ready()`: not yet satisfied; no handler is registered in this checkpoint.
- No tests or database commands were run.

### Call Timing Decision

The previous `verify_payment` and `process_webhook` paths called `activate_user_profile` unconditionally after `lifecycle.apply_provider_result` returned, outside its `transaction.atomic` block. Dispatch preserves that unconditional timing, including for duplicate webhooks; the membership handler will retain the existing guard in `activate_user_profile`.

### Behavior and Open Items

Membership activation is temporarily not dispatched because no handler is registered yet. This is the intended checkpoint 2 behavior and is expected to be restored in checkpoint 3. The current `apply_provider_result` refreshes the payment after order recalculation, addressing the previously suspected stale related-order state. This has not been runtime-verified.

`payments/serializers.py` still imports `accounts.models`, so the dependency-direction requirement is not yet fully satisfied.

That import is exclusively in the deprecated manual-claim path, which is out of scope and must remain untouched. No alternative was applied because it would require changing that protected path.

### Files

- Added `payments/registry.py`.
- Updated `payments/lifecycle.py`.
- Updated `payments/services.py`.
- Updated `docs/payments-decoupling/step-3-report.md`.