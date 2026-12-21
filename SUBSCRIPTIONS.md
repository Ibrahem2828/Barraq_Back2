# Subscriptions Core

Phase Admin-2 adds an internal subscription system. It does not integrate Stripe, PayPal, or any external payment provider.

## Models

- `SubscriptionPlan`: Free, Premium, Pro, School plan definitions with `features` and `limits`.
- `UserSubscription`: one current subscription per user.
- `SubscriptionUsage`: monthly usage counters.
- `SubscriptionEvent`: local subscription lifecycle events.
- `TokenPolicy`: one row, the two global token numbers an admin sets from the dashboard.
- `TokenEntry` / `TokenHold` / `CashPayment`: the token wallet ledger (see "Token credits" below).

Every user should have a Free subscription. Services still fall back to Free if a subscription row is missing.

## Default Plans

- `free`: 3 collections, 20 sources, 50 MB per file, 200 MB storage, all five characters enabled (Kholasa and Sada 10 requests/month each), 20 AI requests/month in total. Migration `subscriptions.0004` applies this to databases seeded earlier.
- `premium`: 50 collections, 500 sources, 50 MB per file, 5000 MB storage, all characters enabled.
- `pro`: higher individual limits for intensive use, all characters enabled.
- `school`: institutional custom plan with very high limits, hidden from public plan listing by default.

## Token credits

A plan limits requests; the wallet meters what those requests cost. The two
are separate on purpose, and both apply.

- `SubscriptionPlan.tokens_per_period`: the token credit the plan grants, once
  per calendar month, to whoever is on it. `0` means the plan grants no
  tokens -- it does not mean unlimited.
- `TokenPolicy.welcome_tokens`: the one-time grant a student claims at
  `POST /api/v1/subscriptions/wallet/`. `0` means no welcome grant is on offer
  and the claim is refused.
- `TokenPolicy.max_job_tokens`: the ceiling held against the balance before an
  AI job runs, and the most one job may spend.

All three are set from the dashboard, not from a deploy:

| number | endpoint | permission |
|---|---|---|
| `tokens_per_period` | `PATCH /api/v1/admin/subscription-plans/{id}/` | `subscription_plans.update` |
| `welcome_tokens`, `max_job_tokens` | `PATCH /api/v1/admin/token-policy/` | `tokens.configure` |

Notes that matter when changing them:

- **Grants are per calendar month, keyed on `(subscription, YYYY-MM)`.** A plan
  change resets `current_period_start`, so keying on that date would pay out
  again for every change on a new day. Upgrading mid-month therefore grants
  nothing further until the next month; credit the difference by hand if that
  is wrong for a given student.
- **Raising `welcome_tokens` does not top up students who already claimed.**
  One welcome entry per user, enforced by a unique constraint.
- **Nothing is granted while the wallet is switched off** (`TOKEN_WALLET`
  `enabled` is not `True`), because `reserve()` and `settle()` are inert then
  and the balance would be a number nobody can spend.
- `max_job_tokens` was `TOKEN_WALLET["max_job_tokens"]`. The row is seeded from
  it on first use and the environment is ignored from then on, so a deploy
  cannot undo an admin's change.
- A plan's `tokens_per_period` is seeded once by `bootstrap_baraq`, from the
  plan's own `max_ai_requests_per_month` priced at `TOKENS_PER_AI_REQUEST_SEED`
  (6,500 tokens a call, measured 2026-12-21 in
  `docs/audits/2026-12-21-ai-skills-and-ingestion`). Re-running bootstrap does
  not overwrite it.
- Every change to `TokenPolicy` is written to the audit log as
  `token_policy.update`, with the before and after values.

## Enforcement

All checks go through `apps.subscriptions.services`.

- Creating a student source collection checks `can_create_collection`.
- Uploading a student source checks `can_upload_source`.
- Using source or collection characters checks `can_use_character`.
- Successful creates/uploads/character calls consume monthly usage.

Admin APIs are not blocked by student plan limits.

## Student APIs

- `GET /api/subscriptions/me/`: current plan, subscription, usage, limits, features, and remaining limits.
- `GET /api/subscriptions/plans/`: active public plans.

Both require normal JWT authentication and only expose the current user context.

## Admin APIs

- `GET|POST /api/admin/subscription-plans/`
- `GET|PATCH|DELETE /api/admin/subscription-plans/{id}/`
- `GET /api/admin/user-subscriptions/`
- `GET|PATCH /api/admin/user-subscriptions/{id}/`
- `POST /api/admin/users/{id}/activate-subscription/` (the only way to grant a paid plan)
- `GET|PATCH /api/v1/admin/token-policy/` (permission `tokens.configure`)
- `GET /api/admin/subscription-activations/` and `/{id}/` (read-only ledger)
- `POST /api/admin/users/{id}/change-subscription/`
- `POST /api/admin/users/{id}/cancel-subscription/`
- `GET /api/admin/subscription-usage/`

These endpoints require the existing Admin RBAC permissions:

- `subscription_plans.view`
- `subscription_plans.create`
- `subscription_plans.update`
- `subscription_plans.delete`
- `subscriptions.view`
- `subscriptions.update`
- `subscriptions.cancel`
- `subscriptions.activate` (super_admin and finance only; seeded by `admin_dashboard.0009`)

Admin subscription changes write `AuditLog` rows.

## Manual activation of a paid plan

Baraq takes no payments itself. The student pays through an outside channel
(bank transfer, cash, wallet, external gateway); staff verify the payment and
record it with `POST /api/admin/users/{id}/activate-subscription/`:

```json
{"plan_code": "premium", "payment_method": "bank_transfer",
 "payment_reference": "TRX-2026/10/00123", "current_period_end": null, "note": ""}
```

Rules, all enforced in `apps/subscriptions/activation.py`:

- **One receipt, one activation.** The reference is globally unique after
  normalisation (case- and whitespace-insensitive). Repeating the same request
  (same reference, student, plan) is answered with `200` and the original
  activation and changes nothing; the same reference for a different student or
  plan is `409 payment_reference_already_used`.
- **Atomic with its audit trail.** The activation row, the subscription change
  and the `subscription.manually_activated` audit entry commit together; if the
  audit write fails, nothing is granted.
- **Period.** Monthly = +1 month, yearly = +12, lifetime = no end, custom needs
  an explicit `current_period_end`. An early renewal of a running plan continues
  from its end. An explicit end must be in the future, within 5 years, and may
  not shorten what the student already has.
- **No card data.** A valid card number is refused as a reference; no amount or
  bank detail is stored (see `test_finance_boundary`).
- **No other door.** `change-subscription` and `PATCH user-subscriptions/{id}/`
  can still downgrade, cancel, pause and edit metadata, but refuse
  (`400 payment_activation_required`) to grant a paid plan, make a paid plan
  active/trialing again, or extend its end.
- **Immutable ledger.** `SubscriptionActivation` rows cannot be edited or
  deleted; deleting an account keeps them (anonymised user, or a null link on a
  hard delete).

## Limit Errors

Limit errors return a DRF error response, not `500`.

Examples:

```json
{
  "detail": "لقد وصلت إلى الحد الأقصى للمصادر في خطتك الحالية.",
  "code": "source_limit_reached",
  "limit": 20,
  "usage": 20
}
```

```json
{
  "detail": "هذه الشخصية غير متاحة في خطتك الحالية.",
  "code": "character_not_allowed",
  "character": "kholasa"
}
```

## Future Payment Integration

The model already has provider fields such as `provider`, `provider_subscription_id`, and metadata. A future Stripe integration should map webhook events into `UserSubscription` and `SubscriptionEvent` without changing student-facing source or character APIs.
