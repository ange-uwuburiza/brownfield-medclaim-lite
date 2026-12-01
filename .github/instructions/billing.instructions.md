---
applyTo: "medclaim/billing/**/*.py"
---

# Billing instructions

Follow the [repository instructions](../../AGENTS.md) and the canonical
[billing module rules](../../medclaim/billing/AGENTS.md).

- Preserve era-1 behavior; extract small pieces, not whole-module rewrites.
  Add focused pytest safety-net coverage before changing behavior.
- Use integer cents and `patient_id`; never use floating-point money or log
  patient names or MRNs.
- Read ADR-003 before contract work. Contracts should use each claim's service
  date, but `resolve_contract()` currently ignores it. Characterization and
  behavior-preserving refactoring must retain that defect until a separate,
  explicitly approved fix.
- Read ADR-002 before void/history work. Keep `is_deleted IS NOT 1`, including
  active NULL rows. Use `void_claim()` for new voids and preserve audit records.
- Balance is charges minus adjustments minus remittance payments; allowance
  estimates do not change it.
- Read ADR-004 before renderer work. Do not change or remove
  `render_statement_legacy()` or add callers. Do not extend `member_aging()`.
- Cover renewed contracts, tri-state voids, cents-based totals, adjustments,
  remittances, rendered output, and statement persistence.
