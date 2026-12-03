"""Exercise the three statement collaborators independently of the orchestrator."""

import sqlite3
from collections.abc import Iterator
from datetime import datetime

import pytest
from pytest_mock import MockerFixture

from medclaim import db
from medclaim.billing import statement
from medclaim.models import Contract, StatementLine


@pytest.fixture
def connection() -> Iterator[sqlite3.Connection]:
    """Provide an isolated database without changing the active application DB."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        db.init_schema(conn)
        yield conn
    finally:
        conn.close()


def test_aggregation_filters_orders_and_sums_actual_payments(
    connection: sqlite3.Connection,
) -> None:
    connection.executemany(
        "INSERT INTO claims (id, patient_id, payer_id, service_date, amount_cents, "
        "adjustment_cents, is_deleted) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("C-LATER", "P-TEST", "BCBS-001", "2024-02-01", 10_001, 801, 0),
            ("C-OLD", "P-TEST", "UHC-003", "2023-12-31", 5_000, 0, None),
            ("C-VOID", "P-TEST", "BCBS-001", "2024-03-01", 99_999, 100, 1),
            ("C-OTHER", "P-OTHER", "BCBS-001", "2024-04-01", 99_999, 0, 0),
        ],
    )
    connection.executemany(
        "INSERT INTO remittances VALUES (?, ?, ?, ?)",
        [
            ("R-ONE", "C-LATER", 1_000, "2024-02-02"),
            ("R-TWO", "C-LATER", 1_500, "2024-02-03"),
            ("R-VOID", "C-VOID", 20_000, "2024-03-02"),
        ],
    )

    totals = statement._aggregate_claims(connection, "P-TEST")

    assert (totals.charges, totals.adjustments, totals.payments) == (15_001, 801, 2_500)
    assert totals.balance == 11_700
    assert totals.newest_service_date == "2024-02-01"
    assert totals.working == [
        {
            "id": "C-OLD", "service_date": "2023-12-31", "month": "2023-12",
            "charge": 5_000, "adjustment": 0, "paid": 0, "status": "submitted",
        },
        {
            "id": "C-LATER", "service_date": "2024-02-01", "month": "2024-02",
            "charge": 10_001, "adjustment": 801, "paid": 2_500, "status": "submitted",
        },
    ]


def test_aggregation_without_claims_has_zero_totals(connection: sqlite3.Connection) -> None:
    assert statement._aggregate_claims(connection, "P-NOT-PRESENT") == statement._ClaimTotals(
        0, 0, 0, None, [],
    )


@pytest.mark.parametrize("service_date", ["2023-12-31", "2024-01-01"])
def test_resolution_delegates_the_supplied_date_once(
    service_date: str, mocker: MockerFixture,
) -> None:
    contract = Contract(70, "BCBS-001", "2024-01-01")
    resolver = mocker.patch.object(statement, "resolve_contract", return_value=contract)

    assert statement._resolve_statement_contract("BCBS-001", service_date) == (
        contract, service_date, 70,
    )
    resolver.assert_called_once_with("BCBS-001", service_date)


def test_resolution_without_claims_uses_current_utc_date(mocker: MockerFixture) -> None:
    clock = mocker.patch.object(statement, "datetime")
    clock.utcnow.return_value = datetime(2024, 7, 1, 23, 59, 59)
    resolver = mocker.patch.object(statement, "resolve_contract", return_value=None)

    assert statement._resolve_statement_contract("NO-CONTRACT", None) == (
        None, "2024-07-01", 0,
    )
    resolver.assert_called_once_with("NO-CONTRACT", "2024-07-01")


@pytest.mark.parametrize(
    ("service_date", "expected"),
    [
        ("2023-12-31", Contract(80, "BCBS-001", "2023-01-01", "2023-12-31")),
        ("2024-01-01", Contract(70, "BCBS-001", "2024-01-01", None)),
    ],
)
def test_resolution_uses_contract_at_boundary(
    client: str, service_date: str, expected: Contract,
) -> None:
    contract, as_of, rate = statement._resolve_statement_contract("BCBS-001", service_date)

    assert contract == expected
    assert (as_of, rate) == (service_date, expected.rate_pct)


def test_renderer_needs_no_database_and_preserves_exact_empty_output(
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(db, "connect", side_effect=AssertionError("Renderer must not access DB"))
    clock = mocker.patch.object(statement, "datetime")
    clock.utcnow.return_value = datetime(2024, 7, 1)

    result = statement._render_statement(
        "P-TEST", "NO-CONTRACT", None, "2024-07-01", 0,
        statement._ClaimTotals(0, 0, 0, None, []), {},
    )

    assert result.lines == []
    assert result.text == """============================================
PATIENT STATEMENT
Account: P-TEST
Payer:   NO-CONTRACT
============================================

============================================
Total charges              0
Total adjustments          0
Payments received          0
Balance due                0
Claims on statement: 0
============================================

Summary by service month
--------------------------------------------

Messages
--------------------------------------------
  Your account is paid in full. Thank you.

============================================"""


@pytest.mark.parametrize(
    ("adjustment", "payment", "balance", "estimate"),
    [(801, 0, 9_200, 2_200), (4_000, 0, 6_001, 0), (801, 2_500, 6_700, 0)],
)
def test_renderer_keeps_cents_rounding_estimate_clamping_and_partial_payment_rules(
    mocker: MockerFixture, adjustment: int, payment: int, balance: int, estimate: int,
) -> None:
    clock = mocker.patch.object(statement, "datetime", wraps=datetime)
    clock.utcnow.return_value = datetime(2024, 7, 1)
    mocker.patch.object(db, "connect", side_effect=AssertionError("Renderer must not access DB"))
    totals = statement._ClaimTotals(
        10_001, adjustment, payment, "2024-01-01",
        [{
            "id": "C-TEST", "service_date": "2024-01-01", "month": "2024-01",
            "charge": 10_001, "adjustment": adjustment, "paid": payment, "status": "denied",
        }],
    )

    result = statement._render_statement(
        "P-TEST", "BCBS-001", Contract(70, "BCBS-001", "2024-01-01"),
        "2024-01-01", 70, totals, {"2024-01-01": 70},
    )

    assert result.lines == [StatementLine("C-TEST", "2024-01-01", 10_001, False)]
    assert totals.balance == balance
    assert totals.working[0]["expected_allowed"] == 7_000
    assert totals.working[0]["patient_due"] == estimate
    assert "  C-TEST            10001 [denied]" in result.text
    assert f"      adjustment        -{adjustment:8d}" in result.text
    assert f"Balance due       {balance:10d}" in result.text
    assert f"  2024-01    charges    10001  adjust {adjustment:8d}" in result.text
    if estimate:
        assert f"Estimated to owe  {estimate:10d}" in result.text
        assert f"Aging  0-30 0  31-60 0  61-90 0  90+ {estimate}" in result.text
        assert "** account past due: balance over 90 days **" in result.text
    else:
        assert "Estimated to owe" not in result.text
        assert "past due" not in result.text
    if payment:
        assert "  C-TEST         paid     2500  (24% of charge)" in result.text
