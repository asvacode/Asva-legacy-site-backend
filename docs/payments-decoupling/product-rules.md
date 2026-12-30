# Payments decoupling: product rules

**Status:** Approved  
**Scope:** Step 1 of 8. This document records product rules for later steps; it does not change current behavior. Ticketing is out of scope.

## Verified code facts

- **Account and membership fields:** `UserProfile.user` and `Order.user` point to `settings.AUTH_USER_MODEL`. `UserProfile.is_active` defaults to `False`; it is the membership flag used by the current membership grant service. The settings file does not override `AUTH_USER_MODEL`, so Django's configured default applies in this repository. [F1] [F2] [F3]
- **Signup:** `RegisterSerializer.create` explicitly creates an active account and creates its profile without overriding the profile's `False` default. [F2] [F4]
- **ExistingMembers import:** `import_existing_members.Command.handle` imports normalized phone numbers as `ExistingMember` rows. It does not create a `User` or `UserProfile`, and therefore sets neither `User.is_active` nor `UserProfile.is_active` at seed/import time. [F5]
- **Existing-member activation:** `ExistingMemberActivationView.post` is a separate, payment-free flow. It sets `User.is_active=True` and either creates a profile with `is_active=True` or activates an existing profile. [F6]
- **All application-level membership-true paths found:** `activate_user_profile` sets `UserProfile.is_active=True` only for a succeeded `MEMBERSHIP` order. It finds an account by the order's user FK or, for a guest order, by `guest_email`. `verify_payment` and `process_webhook` both call this service after applying the provider result. The existing-member activation flow is the other explicit profile-activation path. The registered `UserProfileAdmin` can also edit the field through Django's default change form, but defines no custom activation action. [F7] [F8] [F11]
- **All explicit account-true writes found in app code:** signup; existing-member activation; `AdminConfirmPaymentView.post`; and `PaymentClaimAdmin.mark_confirmed`. The latter two mark `User.is_active=True`, not `UserProfile.is_active=True`. The `seed_admin` command creates/saves a Django user without specifying `is_active`, so it uses the configured user model's default rather than an explicit assignment. [F4] [F6] [F9] [F10] [F11]
- **Manual claim behavior:** `POST /api/payments/claim` creates a pending claim. The admin confirmation view and admin action mark the claim confirmed and set the linked user's account active; neither currently activates the membership profile. [F12] [F9] [F10]
- **Login and access checks:** the ordinary username/email login delegates to SimpleJWT, which uses account status; it does not check `UserProfile.is_active` or add `membership_active` to the token response. The special phone-number lookup for an `ExistingMember` additionally requires an active user and an active matching profile. Protected API views currently use `IsAuthenticated`/`IsAdminUser`; no view permission checks `UserProfile.is_active`. [F13] [F14] [F15]
- **Current access on candidate endpoints:** `GET /api/me/profile` and `GET /api/payments/claims/me` explicitly require authentication. `GET /api/payments/orders/<slug:pk>` uses `IsAuthenticatedOrReadOnly`, so safe reads are currently public. Authenticated CMS routes are teams, team join requests, links, internships, documents, and certificates; they require an active account but do not require active membership. [F14] [F15] [F16] [F17]

## Decisions

### 1. Login policy

**Question:** Can a registered user whose `UserProfile.is_active=False` log in, and should the login response include `membership_active`?

**Options and trade-offs:**
- **Yes; include `membership_active` (recommended).** Keeps account creation/login separate from paid membership and lets clients display membership state. Requires clients to treat membership status separately from token validity.
- **No; block login until membership is active.** Simpler for clients that assume every account is a member, but couples account access to payment and prevents unpaid users from entering account-level flows.
- **Allow login but omit the field.** Separates login from membership but forces clients to make another request to learn membership status.

**Recommendation:** Yes. A registered account may log in while unpaid/inactive for membership; return a clear `membership_active` value. Resolve the current inconsistency where phone login for an `ExistingMember` checks the profile flag but ordinary username/email login does not. [F13]

**Final answer:** Unpaid accounts do not log in. Return a membership-specific response for inactive membership. This supersedes the earlier answer to allow unpaid login with `membership_active`.

### 2. Membership flag naming

**Question:** How should code make clear that `UserProfile.is_active` means membership, while `User.is_active` means account status?

**Options and trade-offs:**
- **(a) Keep `is_active` and document it (recommended).** Lowest risk to ExistingMembers data, database schema, and existing queries; does not itself prevent ambiguous code.
- **(b) Keep the database field and add a `membership_active` property alias.** Improves call-site clarity without a schema migration; introduces two names for one state and requires care around filters/serialization.
- **(c) Rename the field with a migration.** Clearest single name in the model but highest compatibility/data-migration risk, including existing queries and deployments.

**Recommendation:** (a), the lowest-risk option for existing data and queries. Use explicit wording in product rules and future code; revisit an alias only if call-site ambiguity persists.

**Final answer:** (c) Rename the database field with a migration. This deliberately accepts migration and query-compatibility work despite the higher risk noted above.

### 3. Account status versus membership

**Question:** Should `User.is_active` mean that the account may exist and authenticate, with payment code prohibited from writing it? Should only admin actions change it after account creation?

**Options and trade-offs:**
- **Adopt that separation (recommended):** signup/provisioning may initialize the account as active; afterward account-status changes are an admin responsibility, and payment processing changes membership only. This prevents a payment result from silently reactivating a disabled account. It requires changing/retiring the two legacy claim-confirmation writes and deciding how the existing-member activation flow applies to an already-created inactive user.
- **Preserve current behavior:** keeps existing-member activation and manual claim confirmation behavior, but account state remains coupled to flows other than account administration.
- **Allow a defined non-admin exception:** preserves a specifically approved flow (such as ExistingMember activation) while prohibiting payment handlers from changing account status; the exception must be named and bounded.

**Recommendation:** Adopt the separation after initial account provisioning. Do not let Paystack or manual payment confirmation write `User.is_active`. Treat ExistingMember activation as an explicit provisioning exception only if approved; the current endpoint can also reactivate an already-existing inactive account. [F4] [F6] [F9] [F10]

**Final answer:** Preserve current writes, including claim confirmation. This retains the ExistingMember activation and legacy claim-confirmation account-status writes described above; it does not authorize Paystack handlers to change `User.is_active`.

### 4. Definition of “paid”

**Question:** What evidence is sufficient to grant membership going forward, and what should happen to legacy grant paths?

**Options and trade-offs:**
- **Paystack success only, plus the separately approved ExistingMember exception (recommended):** a verified successful Paystack result from webhook or verify grants membership; imported ExistingMember records retain their separate payment-skipping onboarding path. This makes the payment rule auditable but requires stopping or adapting legacy claim confirmation.
- **Keep manual confirmation as a grant path:** supports historical/offline payments, but weakens the definition of “paid” and leaves a second source of membership truth.
- **Route every grant through one shared membership function:** centralizes state changes, but a manual claim still needs an independently approved validation rule before it can truthfully be treated as Paystack success.

**Recommendation / proposed rules:**
- **Paystack verify/webhook:** only a provider-confirmed succeeded payment for a `MEMBERSHIP` order grants membership through the shared membership service. [F7] [F8]
- **Manual claim endpoint and confirmations:** do not grant membership unless a separate rule explicitly authorizes them; the current confirmation paths only set account status, not the membership flag. Resolve their behavior in Decision 5. [F9] [F10] [F12]
- **ExistingMembers:** retain the Excel-derived roster and its payment-skipping activation flow for roster-matched people only, if that exception remains approved. Importing the sheet itself creates roster rows, not active accounts or profiles. [F5] [F6]

**Final answer:** Only verified Paystack success grants membership, with payment-free activation retained as a separate exception for roster-matched ExistingMembers. Keep current manual claim behavior; it does not currently grant `UserProfile` membership, though confirmation does set `User.is_active=True`.

### 5. Deprecated manual claim endpoints

**Question:** What should the legacy claim API and admin confirmation paths do, and is `AdminConfirmPaymentView` allowed to set `User.is_active=True`?

**Options and trade-offs:**
- **(a) Keep routes, return a clear deprecation response/410, and make no data changes (recommended).** Prevents this unverified path from granting account or membership state while honoring the instruction not to remove endpoints in this branch. Existing clients must migrate.
- **(b) Keep behavior but route confirmation through the Paystack membership function.** Reuses the membership writer, but must not falsely label an offline claim as a Paystack success; requires a valid separate verification rule.
- **(c) Preserve behavior unchanged until a later branch.** Lowest immediate compatibility risk, but retains account activation through a payment-claim UI and leaves behavior contrary to the proposed account/membership separation.

**Recommendation:** (a). Keep the endpoint paths and admin surfaces present, but stop mutation/grant behavior with a clear deprecation result. Under the admin-only-after-provisioning rule, `AdminConfirmPaymentView` must not set `User.is_active=True`; confirmation is an admin action, but it is a payment-claim action rather than an explicit account-status action. Apply the same rule to the `PaymentClaimAdmin.mark_confirmed` action. [F9] [F10] [F12]

**Final answer:** Keep current claim behavior unchanged until a later branch; do not remove the routes/admin surfaces in this branch. `AdminConfirmPaymentView` may continue setting `User.is_active=True`, and the matching admin action remains unchanged. This is a deliberate exception to the stricter recommendation above; claim confirmation still does not currently set `UserProfile.is_active`.

### 6. Payment succeeds after admin deactivates the account

**Question:** If a payment succeeds for an account that an admin has since deactivated, what should the system do?

**Options and trade-offs:**
- **Record payment and membership only:** preserves payment truth and can mark the profile active, while keeping account access disabled. The paid-but-disabled state must be understood by support and clients.
- **Automatically refund:** avoids holding payment for an account that cannot log in, but creates refund timing/provider-failure complexity and may be inappropriate if the admin action was unrelated.
- **Flag for admin review (recommended):** avoids silently reactivating the account or refunding without context; requires an operational review queue and a resolution policy.

**Recommendation:** Flag for admin review; do not reactivate the account automatically. This is a proposed policy, not current behavior.

**Final answer:** Deferred. There is no dedicated account-deactivation feature implemented yet, so this policy has no current weight. Revisit if/when that feature is introduced.

### 7. Login error messages

**Question:** Should disabled/blocked accounts and unpaid accounts receive the same login-level error?

**Options and trade-offs:**
- **Use the same generic login failure for blocked/disabled and unpaid states (recommended).** Avoids revealing account or membership state through authentication errors. An active but unpaid account still logs in successfully under Decision 1.
- **Return distinct errors.** More actionable to the user, but reveals whether an account exists or is blocked and risks implying that payment is required to authenticate.

**Recommendation:** Use a generic credential/account error for login failures without distinguishing blacklisted/disabled from unpaid status. Do not make unpaid status a login failure; return successful authentication plus `membership_active=false`. [F13]

**Final answer:** Unpaid login is unsuccessful with a membership-specific response. Blacklisted/disabled or invalid-account failures remain generic, so they do not receive the same message as unpaid accounts. This overrides the recommendation to use the same generic login failure for both.

### 8. Members-only endpoints

**Question:** Which authenticated endpoints should require active membership, and which should require only an active account?

**Options and trade-offs:**
- **Require membership for CMS member resources (recommended list below); account-only for account/payment-history endpoints.** Reflects the current authenticated CMS surface and separates member benefits from account maintenance. Confirm the product intent for each listed resource before implementation.
- **Require only an active account for all current authenticated endpoints.** Simplest and most permissive, but allows unpaid accounts to use member resources.
- **Choose membership individually by endpoint.** Most precise, but needs an explicit rule for every route and consistent enforcement.

**Recommendation / proposed classification:**
- **Require active membership:** `GET /api/cms/teams`, `GET|POST /api/cms/teams/join`, `GET /api/cms/links`, `GET /api/cms/internships`, `GET /api/cms/documents`, and `GET /api/cms/certificates`.
- **Require only an active account:** `GET /api/me/profile`, `GET /api/payments/claims/me`, and `GET /api/payments/orders/<slug:pk>`.
- **No membership gate proposed:** public content/events and payment create/initialize/verify/webhook flows; admin payment routes remain admin-only. Event/ticket purchase and access rules are out of scope for this branch.

These are recommendations, not existing membership checks: the CMS views currently enforce authentication only, and the account/payment endpoints listed above do not check `UserProfile.is_active`. [F14] [F15] [F16] [F17]

**Final answer:** Require active membership for every endpoint listed above except `GET /api/payments/claims/me`. This includes `GET /api/me/profile` and `GET /api/payments/orders/<slug:pk>`. Public content/events and admin payment routes remain as classified above; ticketing stays out of scope.

## Open items

Decisions 1–5, 7, and 8 are recorded. Decision 6 is deferred because there is no dedicated account-deactivation feature implemented yet; revisit this payment policy if/when that feature is introduced. No decision is blocking approval for this step.

## Evidence references

- **[F1]** `accounts/models.py` — `UserProfile.user`, `ExistingMember.user`; `payments/models.py` — `Order.user` (all use `settings.AUTH_USER_MODEL`). `asva_backend/settings.py` has no explicit `AUTH_USER_MODEL` assignment.
- **[F2]** `accounts/models.py` — `UserProfile.is_active` field declaration (`default=False`).
- **[F3]** `accounts/services.py` — `activate_user_profile`.
- **[F4]** `accounts/serializers.py` — `RegisterSerializer.create`.
- **[F5]** `accounts/management/commands/import_existing_members.py` — `Command.handle`.
- **[F6]** `accounts/views.py` — `ExistingMemberActivationView.post`.
- **[F7]** `accounts/services.py` — `activate_user_profile`.
- **[F8]** `payments/services.py` — `verify_payment`, `process_webhook`.
- **[F9]** `payments/views.py` — `AdminConfirmPaymentView.post`.
- **[F10]** `payments/admin.py` — `PaymentClaimAdmin.mark_confirmed`.
- **[F11]** `accounts/management/commands/seed_admin.py` — `Command._create_super_admin`; `accounts/admin.py` — `UserProfileAdmin`.
- **[F12]** `payments/serializers.py` — `PaymentClaimCreateSerializer.create`; `payments/views.py` — `CreatePaymentClaimView.perform_create`, `AdminConfirmPaymentView.post`; `payments/admin.py` — `PaymentClaimAdmin.mark_confirmed`.
- **[F13]** `accounts/serializers.py` — `EmailOrUsernameTokenSerializer.validate`; `accounts/views.py` — `EmailOrUsernameTokenView`.
- **[F14]** `accounts/views.py` — `ProfileView.get`; `payments/views.py` — `MyPaymentClaimsView.get_queryset`, `RetrieveOrderView`.
- **[F15]** `cms/views.py` — `TeamListView`, `TeamJoinRequestView`, `LinkListView`, `InternshipListView`, `DocumentListView`, `CertificateListView`.
- **[F16]** `cms/urls.py` — CMS route declarations; `accounts/me_urls.py` — profile route; `payments/urls.py` — payment route declarations.
- **[F17]** `asva_backend/settings.py` — `REST_FRAMEWORK.DEFAULT_PERMISSION_CLASSES`; `payments/views.py` — per-view permission declarations.
