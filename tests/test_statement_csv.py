import csv
from io import StringIO

import pytest
from fastapi.testclient import TestClient

from medclaim import db
from medclaim.api import app
from medclaim.billing.csv_export import render_statement_csv
from medclaim.claims import void_claim
from medclaim.models import Statement, StatementLine


def test_csv_quotes_fields_and_preserves_flags() -> None:
    statement = Statement(
        patient_id="P-CSV",
        total_charges_cents=12345,
        total_adjustments_cents=234,
        balance_cents=10000,
        lines=[StatementLine('C,"quoted"\nline', "2024-06-01", 12345, True)],
    )

    rows = list(csv.reader(StringIO(render_statement_csv(statement))))

    assert rows == [
        [
            "claim_id", "service_date", "charge", "is_voided",
            "total_charges", "total_adjustments", "balance",
        ],
        ['C,"quoted"\nline', "2024-06-01", "123.45", "true", "", "", ""],
        ["TOTALS", "", "", "", "123.45", "2.34", "100.00"],
    ]


@pytest.mark.parametrize(
    ("cents", "formatted"),
    [(0, "0.00"), (1, "0.01"), (-1, "-0.01"), (-101, "-1.01"),
     (9007199254740993, "90071992547409.93")],
)
def test_csv_formats_money_without_float_rounding(cents: int, formatted: str) -> None:
    statement = Statement(
        patient_id="P-CSV",
        total_charges_cents=cents,
        total_adjustments_cents=cents,
        balance_cents=cents,
        lines=[StatementLine("C-CSV", "2024-06-01", cents)],
    )

    rows = list(csv.reader(StringIO(render_statement_csv(statement))))

    assert rows[1][2] == formatted
    assert rows[-1][4:] == [formatted, formatted, formatted]


def test_csv_endpoint_uses_current_statement_and_persists_totals(client, seed) -> None:
    first = seed.claim(
        "P-2001", 12345, adjustment_cents=234, service_date="2023-12-31",
    )
    second = seed.claim("P-2001", 101, service_date="2024-01-01")
    voided = seed.claim("P-2001", 99999)
    void_claim(voided.id, reason="duplicate")
    conn = db.connect()
    try:
        conn.execute("UPDATE claims SET is_deleted = NULL WHERE id = ?", (first.id,))
        conn.execute(
            "INSERT INTO remittances (id, claim_id, paid_cents, posted_date) "
            "VALUES (?, ?, ?, ?)",
            ("R-CSV", first.id, 1000, "2024-06-20"),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(app) as http:
        response = http.get("/patients/P-2001/statement.csv")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="statement.csv"'
    rows = list(csv.DictReader(StringIO(response.text)))
    assert [(row["claim_id"], row["service_date"], row["charge"], row["is_voided"])
            for row in rows[:-1]] == [
        (first.id, "2023-12-31", "123.45", "false"),
        (second.id, "2024-01-01", "1.01", "false"),
    ]
    assert rows[-1] == {
        "claim_id": "TOTALS", "service_date": "", "charge": "", "is_voided": "",
        "total_charges": "124.46", "total_adjustments": "2.34", "balance": "112.12",
    }
    conn = db.connect()
    try:
        stored = conn.execute(
            "SELECT total_charges_cents, total_adjustments_cents, balance_cents "
            "FROM statements WHERE patient_id = ?",
            ("P-2001",),
        ).fetchall()
    finally:
        conn.close()
    assert [tuple(row) for row in stored] == [(12446, 234, 11212)]


@pytest.mark.parametrize("patient_id", ["P-2001", "P-NOT-FOUND"])
def test_csv_endpoint_empty_statement_matches_json_behavior(client, patient_id: str) -> None:
    with TestClient(app) as http:
        response = http.get(f"/patients/{patient_id}/statement.csv")

    assert response.status_code == 200
    rows = list(csv.reader(StringIO(response.text)))
    assert len(rows) == 2
    assert rows[-1] == ["TOTALS", "", "", "", "0.00", "0.00", "0.00"]
