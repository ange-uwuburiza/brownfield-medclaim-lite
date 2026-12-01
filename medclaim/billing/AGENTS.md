# Billing module rules

Preserve era-1 behavior; extract small pieces rather than rewriting modules.
Read the relevant ADR before changing billing behavior. New code follows the
root era-3 conventions.

- **Money:** integer cents only. Format as dollars/cents only at an export or UI
  boundary; never use floating-point arithmetic.
- **Identifiers:** use `patient_id` in new code, not `pat_id` or `member_ref`.
- **Contracts:** read
  [ADR-003](../../docs/adr/ADR-003-contract-resolution-by-date.md).
  Resolve by each claim's service date using `contract_for_date()`. Statement
  code uses the `resolve_contract(payer_id, service_date)` wrapper, but that
  wrapper currently calls `current_contract()` and ignores the date. Do not
  assume it is date-aware; address this defect only in a relevant task with
  regression tests. `current_contract()` ignores renewals and is unsuitable
  for older claims.
- **Voids/history:** read
  [ADR-002](../../docs/adr/ADR-002-claim-soft-delete-and-voiding.md).
  Filter claims with `WHERE is_deleted IS NOT 1` so `0` and `NULL` remain active
  and `1` is hidden. Use `void_claim()` for new voids; preserve audit records.
- **Balance:** `charges - adjustments - remittance payments`. Contract allowance
  estimates never affect the balance.
- **Safety:** never log patient names or MRNs.
- **Legacy:** `build_statement()` has characterization coverage in
  `tests/test_statement_characterization.py`, including known defects.
  Extend that safety net before changing behavior.
  `render_statement_legacy()` is frozen and has one caller; do not change it,
  remove it, or add callers
  ([ADR-004](../../docs/adr/ADR-004-deprecate-legacy-statement-renderer.md)).
  `member_aging()` is unfinished; do not extend it.
- **Tests:** add focused pytest coverage before behavior changes, including
  renewed contracts, tri-state voids, cents-based totals, adjustments, and
  remittance balances, exact text, and persistence. Existing coverage is in
  `tests/test_statement_characterization.py`, `tests/test_contracts.py`,
  `tests/test_statement_history.py`, and `tests/test_claims.py`.
