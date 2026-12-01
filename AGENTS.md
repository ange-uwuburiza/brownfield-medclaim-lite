# Repository instructions

## Context and scope

- Healthcare claims and patient billing service: Python 3.12+, FastAPI,
  Pydantic v2, and SQLite. Keep runtime work local; no Docker, cloud, or external
  service dependencies.
- Read [the domain primer](docs/domain-primer.md) and
  [ADR-001](docs/adr/ADR-001-service-history-and-style.md) before changing code.
  Read the relevant ADR for behavior changes.
- Preserve inherited era-1/era-2 behavior unless the task explicitly changes it.
  Prefer small, tested extractions to module rewrites; avoid unrelated cleanup.
- Additional [billing instructions](medclaim/billing/AGENTS.md) apply within
  that directory.

## Era-3 conventions for new code

- Use descriptive names, type annotations, and useful docstrings. Use
  `patient_id`, not legacy aliases such as `pat_id` or `member_ref`.
- Keep FastAPI handlers thin and Pydantic validation at the HTTP boundary;
  business logic belongs in the domain modules. Reuse shared dataclasses in
  `medclaim/models.py`.
- Reuse existing helpers and the local data-access pattern rather than forcing
  adoption of the half-migrated repository layer. Use `medclaim.db.connect()`,
  parameterized SQL, and reliably close connections.
- Money is integer cents only; never use floating-point arithmetic. Format
  dollars/cents only at export or UI boundaries.
- Never log patient names or MRNs.
- Ruff uses a 100-character line limit. Preserve its legacy exclusions in
  `pyproject.toml`; do not lint-clean inherited modules as incidental work.

## Behavior guardrails

- Active claims include both `is_deleted = 0` and `NULL`; filter with
  `is_deleted IS NOT 1`. Never hard-delete claims. Use the modern `void_claim()`
  path, which also records the audit log
  ([ADR-002](docs/adr/ADR-002-claim-soft-delete-and-voiding.md)).
- Billing contracts depend on each claim's service date, not today's date.
  `resolve_contract()` currently ignores that date: this is a documented defect,
  not behavior to copy. Fix it only within an explicitly relevant task
  ([ADR-003](docs/adr/ADR-003-contract-resolution-by-date.md)).
- Balance is charges minus adjustments minus remittance payments. Contract
  allowance estimates are informational and never change the balance.
- Do not change, remove, or add callers to the frozen legacy renderer
  ([ADR-004](docs/adr/ADR-004-deprecate-legacy-statement-renderer.md)).
  Do not extend the unfinished member-aging feature.

## Setup and validation

Run from the repository root using the selected Python environment:

```text
python -m pip install -e ".[dev]"
python -m pytest
python -m ruff check .
```

- Install dependencies only when setting up the environment or when required
  dependencies are missing.
- Add focused pytest safety-net tests before changing legacy behavior. Run the
  relevant test files first, then the full suite for cross-module changes.
- Fixtures in `tests/conftest.py` seed a fresh temporary database; reuse `client`
  or `seed`. Do not point tests at a development database.
- `make test` first runs `make seed`, which recreates the default development
  database. Prefer direct pytest for nondestructive test runs.
- To intentionally recreate development data:
  `python seed\build_seed.py medclaim.db`. This deletes the target database.
- To serve an already seeded database:
  `python -m uvicorn medclaim.api:app --reload --port 8000`.
- For documentation-only changes, check instructions, links, and commands
  against the repository; no application test run is required.
- Report the changes, validation performed, and any remaining limitations.
