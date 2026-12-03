"""Pin inherited statement behavior, including defects, before extraction."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from pytest_mock import MockerFixture

from medclaim import db
from medclaim.billing import statement
from medclaim.claims import void_claim
from medclaim.models import Statement, StatementLine
from seed import build_seed


class FrozenDatetime(datetime):
    @classmethod
    def utcnow(cls) -> "FrozenDatetime":
        return cls(2024, 7, 1, 12, 0, 0)


class Account:
    patient_id = "P-CHARACTER"

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
        conn = db.connect()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def rows(self, sql: str) -> list[tuple[object, ...]]:
        conn = db.connect()
        try:
            return [tuple(row) for row in conn.execute(sql).fetchall()]
        finally:
            conn.close()

    def claim(
        self,
        claim_id: str = "C-SIMPLE",
        charge: int = 10_001,
        adjustment: int = 0,
        service_date: str = "2024-06-15",
        payer_id: str = "BCBS-001",
        status: str = "submitted",
        is_deleted: int | None = 0,
    ) -> None:
        self.execute(
            "INSERT INTO claims (id, patient_id, payer_id, service_date, amount_cents, "
            "adjustment_cents, status, is_deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (claim_id, self.patient_id, payer_id, service_date, charge, adjustment,
             status, is_deleted),
        )

    def payment(self, payment_id: str, claim_id: str, amount: int) -> None:
        self.execute(
            "INSERT INTO remittances (id, claim_id, paid_cents, posted_date) VALUES (?, ?, ?, ?)",
            (payment_id, claim_id, amount, "2024-06-20"),
        )


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Account]:
    previous_db = db.active_db_path()
    try:
        build_seed.build(str(tmp_path / "characterization.db"))
        helper = Account()
        helper.execute(
            "INSERT INTO patients (patient_id, name, mrn, payer_id) VALUES (?, ?, ?, ?)",
            (helper.patient_id, "Synthetic Patient", "SYNTHETIC-MRN", "BCBS-001"),
        )
        monkeypatch.setattr(statement, "datetime", FrozenDatetime)
        monkeypatch.setattr(
            statement.uuid, "uuid4", lambda: UUID("12345678-1234-5678-1234-567812345678"),
        )
        yield helper
    finally:
        db.set_active_db(previous_db)


def rendered(result: Statement) -> str:
    text = vars(result)["rendered_text"]
    assert isinstance(text, str)
    return text


def test_simple_claim_return_text_and_persistence(account: Account) -> None:
    account.claim()

    result = statement.build_statement(account.patient_id)

    assert result == Statement(
        patient_id=account.patient_id,
        total_charges_cents=10_001,
        total_adjustments_cents=0,
        balance_cents=10_001,
        lines=[StatementLine("C-SIMPLE", "2024-06-15", 10_001, False)],
        statement_id="STMT-123456781234",
    )
    assert rendered(result) == """============================================
PATIENT STATEMENT
Account: P-CHARACTER
Payer:   BCBS-001
Contract as of 2024-06-15: 70% allowed
============================================

Service month 2024-06
--------------------------------------------
  C-SIMPLE          10001
      you may owe (est)      3001
  month charges     10001

============================================
Total charges          10001
Total adjustments          0
Payments received          0
Balance due            10001
Estimated to owe        3001
Claims on statement: 1
============================================

Summary by service month
--------------------------------------------
  2024-06    charges    10001  adjust        0

Messages
--------------------------------------------
  Please remit the balance due by the date
  on your bill.
  Some claims are still with your insurer;
  amounts shown as estimated may change
  once they are processed.

============================================"""
    assert account.rows(
        "SELECT id, patient_id, generated_at, total_charges_cents, "
        "total_adjustments_cents, balance_cents FROM statements"
    ) == [("STMT-123456781234", account.patient_id, "2024-07-01T12:00:00", 10_001, 0, 10_001)]


def test_multiple_months_statuses_use_patient_payer_per_date(
    account: Account, mocker: MockerFixture,
) -> None:
    account.claim("C-FEB-LATE", 5_000, service_date="2024-02-20", status="denied")
    account.claim("C-JAN", 10_000, service_date="2024-01-15")
    account.claim(
        "C-FEB", 20_000, service_date="2024-02-01",
        payer_id="UHC-003", status="adjudicated",
    )
    resolver = mocker.spy(statement, "resolve_contract")

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert [line.claim_id for line in result.lines] == ["C-JAN", "C-FEB", "C-FEB-LATE"]
    assert (result.total_charges_cents, result.total_adjustments_cents,
            result.balance_cents) == (35_000, 0, 35_000)
    assert resolver.call_args_list == [
        mocker.call("BCBS-001", "2024-02-20"),
        mocker.call("BCBS-001", "2024-01-15"),
        mocker.call("BCBS-001", "2024-02-01"),
    ]
    assert text.index("Service month 2024-01") < text.index("Service month 2024-02")
    assert "  C-FEB             20000 [adjudicated]" in text
    assert "  C-FEB-LATE         5000 [denied]" in text
    assert "  2024-01    charges    10000  adjust        0" in text
    assert "  2024-02    charges    25000  adjust        0" in text
    assert "Estimated to owe       10500" in text
    assert "Claims on statement: 3" in text
    assert "UHC-003" not in text


@pytest.mark.parametrize(
    ("adjustment", "balance", "estimate"),
    [(801, 9_200, 2_200), (4_000, 6_001, 0)],
)
def test_adjustment_changes_balance_and_clamps_estimate(
    account: Account, adjustment: int, balance: int, estimate: int,
) -> None:
    account.claim(adjustment=adjustment)

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert result.total_charges_cents == 10_001
    assert result.total_adjustments_cents == adjustment
    assert result.balance_cents == balance
    assert f"      adjustment        -{adjustment:8d}" in text
    assert "Adjustments reflect discounts or" in text
    if estimate:
        assert f"Estimated to owe  {estimate:10d}" in text
    else:
        assert "Estimated to owe" not in text
        assert "you may owe (est)" not in text
    assert account.rows(
        "SELECT total_charges_cents, total_adjustments_cents, balance_cents FROM statements"
    ) == [(10_001, adjustment, balance)]


def test_modern_void_excludes_only_flag_one_including_its_payments(account: Account) -> None:
    account.claim("C-ZERO", 10_000)
    account.claim("C-NULL", 5_000, service_date="2024-06-16", is_deleted=None)
    account.claim("C-VOID", 20_000, adjustment=800, service_date="2024-01-01")
    account.payment("R-VOID", "C-VOID", 3_000)
    void_claim("C-VOID", reason="synthetic duplicate")

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert result.lines == [
        StatementLine("C-ZERO", "2024-06-15", 10_000, False),
        StatementLine("C-NULL", "2024-06-16", 5_000, False),
    ]
    assert (result.total_charges_cents, result.total_adjustments_cents,
            result.balance_cents) == (15_000, 0, 15_000)
    assert "C-VOID" not in text
    assert "Service month 2024-01" not in text
    assert "Estimated to owe        4500" in text
    assert "Payments received          0" in text
    assert "past due" not in text
    assert account.rows(
        "SELECT claim_id, method FROM void_log WHERE claim_id = 'C-VOID'"
    ) == [("C-VOID", "modern")]


def test_legacy_audit_only_void_still_appears_current_defect(account: Account) -> None:
    account.claim("C-LEGACY", 10_000)
    # Reproduce the audit-only state without invoking the legacy PII logger.
    account.execute(
        "INSERT INTO void_log (claim_id, reason, method, voided_at) VALUES (?, ?, ?, ?)",
        ("C-LEGACY", "synthetic duplicate", "legacy", "2024-06-20T00:00:00"),
    )

    result = statement.build_statement(account.patient_id)

    assert result.lines == [StatementLine("C-LEGACY", "2024-06-15", 10_000, False)]
    assert result.balance_cents == 10_000
    assert "C-LEGACY" in rendered(result)


@pytest.mark.parametrize(
    ("service_date", "rate", "estimate"),
    [("2023-12-28", 80, 2_000), ("2023-12-31", 80, 2_000), ("2024-01-01", 70, 3_000)],
)
def test_boundary_claim_uses_service_date_contract(
    account: Account, service_date: str, rate: int, estimate: int,
) -> None:
    account.claim(charge=10_000, service_date=service_date)

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert f"Contract as of {service_date}: {rate}% allowed" in text
    assert f"Estimated to owe  {estimate:10d}" in text
    assert result.balance_cents == 10_000


def test_cross_boundary_claims_use_individual_service_dates(
    account: Account, mocker: MockerFixture,
) -> None:
    account.claim("C-OLD", 10_000, service_date="2023-12-31")
    account.claim("C-NEW", 10_000, service_date="2024-01-01")
    resolver = mocker.spy(statement, "resolve_contract")

    result = statement.build_statement(account.patient_id)

    assert resolver.call_args_list == [
        mocker.call("BCBS-001", "2024-01-01"),
        mocker.call("BCBS-001", "2023-12-31"),
    ]
    assert result.balance_cents == result.total_charges_cents == 20_000
    assert "  C-OLD             10000\n      you may owe (est)      2000" in rendered(result)
    assert "  C-NEW             10000\n      you may owe (est)      3000" in rendered(result)
    assert "Estimated to owe        5000" in rendered(result)
    assert account.rows(
        "SELECT total_charges_cents, total_adjustments_cents, balance_cents FROM statements"
    ) == [(20_000, 0, 20_000)]


def test_partial_remittances_reduce_balance_but_suppress_aging_and_estimate(
    account: Account,
) -> None:
    account.claim(charge=10_000, adjustment=500, service_date="2024-01-01")
    account.payment("R-ONE", "C-SIMPLE", 1_000)
    account.payment("R-TWO", "C-SIMPLE", 1_500)

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert (result.total_charges_cents, result.total_adjustments_cents,
            result.balance_cents) == (10_000, 500, 7_000)
    assert "Payments received       2500" in text
    assert "      payer paid        -    2500" in text
    assert "  C-SIMPLE       paid     2500  (25% of charge)" in text
    assert "  payments total          2500" in text
    assert "Estimated to owe" not in text
    assert "you may owe" not in text
    assert "Aging " not in text
    assert "past due" not in text
    assert account.rows("SELECT balance_cents FROM statements") == [(7_000,)]


@pytest.mark.parametrize(
    ("age", "buckets", "delinquent"),
    [
        (30, (3_000, 0, 0, 0), False),
        (31, (0, 3_000, 0, 0), False),
        (60, (0, 3_000, 0, 0), False),
        (61, (0, 0, 3_000, 0), False),
        (90, (0, 0, 3_000, 0), False),
        (91, (0, 0, 0, 3_000), True),
    ],
)
def test_aging_thresholds(
    account: Account, age: int, buckets: tuple[int, int, int, int], delinquent: bool,
) -> None:
    service_date = (FrozenDatetime.utcnow().date() - timedelta(days=age)).isoformat()
    account.claim(charge=10_000, service_date=service_date)

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert result.balance_cents == 10_000
    if age > 60:
        current, middle, old, oldest = buckets
        assert f"Aging  0-30 {current}  31-60 {middle}  61-90 {old}  90+ {oldest}" in text
    else:
        assert "Aging " not in text
    assert ("** account past due: balance over 90 days **" in text) is delinquent
    assert (
        "Please contact billing to avoid further action." in " ".join(text.split())
    ) is delinquent


def test_aging_rollup_keeps_current_and_31_to_60_buckets(account: Account) -> None:
    for claim_id, date in [
        ("C-CURRENT", "2024-06-15"), ("C-45", "2024-05-17"), ("C-OLD", "2024-03-01"),
    ]:
        account.claim(claim_id, 10_000, service_date=date)

    text = rendered(statement.build_statement(account.patient_id))

    assert "Aging  0-30 3000  31-60 3000  61-90 0  90+ 3000" in text


def test_malformed_legacy_date_is_treated_as_current(account: Account) -> None:
    account.claim(charge=10_000, service_date="not-a-date")
    account.claim("C-OLD", 10_000, service_date="2024-03-01")

    text = rendered(statement.build_statement(account.patient_id))

    assert "Service month not-a-d" in text
    assert "Aging  0-30 3000  31-60 0  61-90 0  90+ 3000" in text


def test_missing_patient_returns_unpersisted_empty_statement(account: Account) -> None:
    result = statement.build_statement("P-NOT-PRESENT")

    assert result == Statement("P-NOT-PRESENT", 0, 0, 0, [], None)
    assert not hasattr(result, "rendered_text")
    assert account.rows("SELECT id FROM statements") == []


def test_existing_patient_without_claims_still_persists(account: Account) -> None:
    result = statement.build_statement(account.patient_id)

    assert result == Statement(account.patient_id, 0, 0, 0, [], "STMT-123456781234")
    assert "Contract as of 2024-07-01: 70% allowed" in rendered(result)
    assert "Claims on statement: 0" in rendered(result)
    assert "Your account is paid in full. Thank you." in rendered(result)
    assert account.rows(
        "SELECT total_charges_cents, total_adjustments_cents, balance_cents FROM statements"
    ) == [(0, 0, 0)]


def test_missing_contract_estimates_full_charge(account: Account) -> None:
    account.execute(
        "UPDATE patients SET payer_id = ? WHERE patient_id = ?",
        ("NO-CONTRACT", account.patient_id),
    )
    account.claim(charge=10_000, payer_id="NO-CONTRACT")

    result = statement.build_statement(account.patient_id)

    assert result.balance_cents == 10_000
    assert "Contract as of" not in rendered(result)
    assert "Estimated to owe       10000" in rendered(result)


def test_missing_historical_contract_does_not_use_newer_claim_rate(account: Account) -> None:
    account.claim("C-UNCOVERED", 10_001, service_date="2022-12-31", adjustment=801)
    account.claim("C-COVERED", 10_001, service_date="2023-12-31", is_deleted=None)
    account.claim("C-PAID", 10_000, service_date="2024-01-01", adjustment=500)
    account.payment("R-PARTIAL", "C-PAID", 2_500)

    result = statement.build_statement(account.patient_id)
    text = rendered(result)

    assert (result.total_charges_cents, result.total_adjustments_cents,
            result.balance_cents) == (30_002, 1_301, 26_201)
    assert "Estimated to owe       11201" in text
    assert "Aging  0-30 0  31-60 0  61-90 0  90+ 11201" in text
    assert account.rows(
        "SELECT total_charges_cents, total_adjustments_cents, balance_cents FROM statements"
    ) == [(30_002, 1_301, 26_201)]


@pytest.mark.parametrize(("payment", "balance"), [(10_000, 0), (12_000, -2_000)])
def test_settlement_and_overpayment_keep_nonpositive_balance(
    account: Account, payment: int, balance: int,
) -> None:
    account.claim(charge=10_000)
    account.payment("R-SETTLED", "C-SIMPLE", payment)

    result = statement.build_statement(account.patient_id)

    assert result.balance_cents == balance
    assert "Your account is paid in full. Thank you." in rendered(result)
    assert "Please remit" not in rendered(result)
    assert account.rows("SELECT balance_cents FROM statements") == [(balance,)]


def test_zero_charge_with_payment_renders_zero_percent(account: Account) -> None:
    account.claim(charge=0)
    account.payment("R-CREDIT", "C-SIMPLE", 100)

    result = statement.build_statement(account.patient_id)

    assert result.balance_cents == -100
    assert "  C-SIMPLE       paid      100  (0% of charge)" in rendered(result)
