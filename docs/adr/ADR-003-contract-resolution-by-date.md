# ADR-003: Contract resolution should use the claim service date

**Status:** Accepted - enforced for statements (T-101)
**Date:** 2023

## Context

Payer contracts renew. The allowed rate that applies to a claim depends on the
claim's **service date**, not on the current date. `contracts.py` provides two
lookups:

- `current_contract(payer_id)` — the latest contract for a payer, ignoring date.
- `contract_for_date(payer_id, service_date)` — the contract in force on a date.

`contract_for_date` is correct for billing. `current_contract` is a convenience
that is only safe when a payer has never renewed.

## Decision

Billing code should resolve contracts with `contract_for_date`. Statements are
generated through a single wrapper, `resolve_contract(payer_id, service_date)`,
so there is one place to get this right.

## Status note

T-101 corrects `resolve_contract` to delegate to `contract_for_date`. Statements
resolve a rate for each distinct claim service date, rather than applying the
newest claim's rate to all claims. Effective and end dates are inclusive; no
applicable contract retains the existing zero-allowance estimate behavior.

The patient's payer remains the statement payer. The header describes its
contract on the newest service date (today for an empty statement), while each
claim's informational estimate uses its own date. Actual balances and stored
totals remain charges minus adjustments minus remittance payments.
