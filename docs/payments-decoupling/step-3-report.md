# Step 3: Payment Handler Registry

> **NOT VERIFIED BY TESTS**

## Checkpoint 1: Registry Only

Checkpoint 1 was not committed separately. It added `payments/registry.py`; no call sites or account handlers were changed.

## Checkpoint 2: Dispatch Wired, No Membership Handler

Commit: `dc22552` (`refactor(payments): dispatch lifecycle handlers`). It contains the registry, payment lifecycle/service changes, and this report. Checkpoint 1 was included; it was not committed separately.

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

## Checkpoint 3: Membership Handler Registered

Checkpoint 3 is committed as `refactor(accounts): register membership payment handler`. `accounts.handlers.handle_membership_payment` delegates to the unchanged `activate_user_profile(order)`, and `AccountsConfig.ready()` registers it for `Order.Purpose.MEMBERSHIP`. `INSTALLED_APPS` contains `"accounts"`, so Django loads the app config through its existing app entry.

### Static Checks

- `venv/bin/python -m py_compile accounts/apps.py accounts/handlers.py payments/registry.py payments/lifecycle.py payments/services.py`: passed (no output).
- Workspace grep for `from accounts|import accounts` under `payments/`: still finds only `payments/serializers.py` in the protected manual-claim serializer.
- Workspace grep for `activate_user_profile` under `payments/`: no matches.
- Handler reachability: `accounts/handlers.py` is imported from `AccountsConfig.ready()`, and `"accounts"` is present in `INSTALLED_APPS`.
- No tests or database commands were run.

### Behavior and Open Items

Membership activation is again dispatched unconditionally after provider-result application, including on duplicate webhooks. The existing success, membership-purpose, user/profile, and idempotence guards remain in `activate_user_profile`. The payment refresh addresses the previously suspected stale related-order state, but it has not been runtime-verified. No additional suspected bugs were identified during this checkpoint.

### Files

- Checkpoint 2 commit `dc22552`: added `payments/registry.py`; updated `payments/lifecycle.py`, `payments/services.py`, and this report.
- Checkpoint 3 commit `refactor(accounts): register membership payment handler`: added `accounts/handlers.py`; updated `accounts/apps.py` and this report.