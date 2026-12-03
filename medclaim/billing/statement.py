"""Inherited statement engine with behavior pinned by characterization tests."""

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import NotRequired, TypedDict

from medclaim import db
# Keep this binding: callers and tests patch the statement module's resolver.
from medclaim.billing.contracts import resolve_contract
from medclaim.models import Contract, Statement, StatementLine


class _WorkingClaim(TypedDict):
    id: str
    service_date: str
    month: str
    charge: int
    adjustment: int
    paid: int
    status: str
    expected_allowed: NotRequired[int]
    patient_due: NotRequired[int]


@dataclass
class _ClaimTotals:
    charges: int
    adjustments: int
    payments: int
    newest_service_date: str | None
    working: list[_WorkingClaim]

    @property
    def balance(self) -> int:
        return self.charges - self.adjustments - self.payments


@dataclass
class _RenderedStatement:
    lines: list[StatementLine]
    text: str


def _aggregate_claims(
    conn: sqlite3.Connection, patient_id: str,
) -> _ClaimTotals:
    """Load active claims and sum cents and remittances in service-date order."""
    claim_rows = conn.execute(
        "select id, patient_id, payer_id, service_date, amount_cents, "
        "adjustment_cents, status, is_deleted "
        "from claims where patient_id = ? and is_deleted is not 1 "
        "order by service_date",
        (patient_id,),
    ).fetchall()
    total_charges = 0
    total_adjustments = 0
    total_payments = 0
    newest_service_date = None
    working: list[_WorkingClaim] = []
    for c in claim_rows:
        charge = c["amount_cents"]
        adjustment = c["adjustment_cents"] or 0

        pay_row = conn.execute(
            "select coalesce(sum(paid_cents), 0) as paid "
            "from remittances where claim_id = ?",
            (c["id"],),
        ).fetchone()
        paid = pay_row["paid"] if pay_row is not None else 0

        total_charges = total_charges + charge
        total_adjustments = total_adjustments + adjustment
        total_payments = total_payments + paid

        sd = c["service_date"]
        if newest_service_date is None or sd > newest_service_date:
            newest_service_date = sd

        month_key = sd[0:7] if sd else "0000-00"
        working.append({
            "id": c["id"],
            "service_date": sd,
            "month": month_key,
            "charge": charge,
            "adjustment": adjustment,
            "paid": paid,
            "status": c["status"],
        })

    return _ClaimTotals(
        total_charges, total_adjustments, total_payments, newest_service_date, working,
    )


def _resolve_statement_contract(
    payer_id: str, newest_service_date: str | None,
) -> tuple[Contract | None, str, int]:
    """Resolve the header contract, using today's date for an empty statement."""
    if newest_service_date is not None:
        as_of = newest_service_date
    else:
        as_of = datetime.utcnow().date().isoformat()
    contract = resolve_contract(payer_id, as_of)
    if contract is not None:
        allowed_rate = contract.rate_pct
    else:
        allowed_rate = 0
    return contract, as_of, allowed_rate


def _prepare_statement_lines(
    working: list[_WorkingClaim], allowed_rates: dict[str, int],
) -> tuple[list[StatementLine], int]:
    """Attach informational estimates without changing the actual balance."""
    lines: list[StatementLine] = []
    estimated_patient_due = 0
    for w in working:
        charge = w["charge"]
        adjustment = w["adjustment"]
        paid = w["paid"]

        expected_allowed = (charge * allowed_rates[w["service_date"]]) // 100
        w["expected_allowed"] = expected_allowed

        if paid > 0:
            w["patient_due"] = 0
        else:
            not_allowed = charge - expected_allowed
            due = not_allowed - adjustment
            if due < 0:
                due = 0
            w["patient_due"] = due
            estimated_patient_due = estimated_patient_due + due

        lines.append(StatementLine(
            claim_id=w["id"],
            service_date=w["service_date"],
            charge_cents=charge,
            is_voided=False,
        ))
    return lines, estimated_patient_due


def _age_claims(working: list[_WorkingClaim]) -> dict[str, int]:
    """Preserve legacy aging, including paid-claim and malformed-date handling."""
    aging = {"0_30": 0, "31_60": 0, "61_90": 0, "over_90": 0}
    today = datetime.utcnow().date()
    for w in working:
        if w["paid"] > 0:
            continue
        try:
            y, m, d = w["service_date"].split("-")
            sdt = datetime(int(y), int(m), int(d)).date()
            age_days = (today - sdt).days
        except Exception:
            # Inherited fallback: malformed dates are treated as current.
            age_days = 0
        owed = w.get("patient_due", 0)
        if age_days <= 30:
            aging["0_30"] = aging["0_30"] + owed
        elif age_days <= 60:
            aging["31_60"] = aging["31_60"] + owed
        elif age_days <= 90:
            aging["61_90"] = aging["61_90"] + owed
        else:
            aging["over_90"] = aging["over_90"] + owed
    return aging


def _render_statement(
    patient_id: str,
    payer_id: str,
    contract: Contract | None,
    as_of: str,
    allowed_rate: int,
    totals: _ClaimTotals,
    allowed_rates: dict[str, int],
) -> _RenderedStatement:
    """Prepare display lines, estimates, aging, and text without database access."""
    lines, estimated_patient_due = _prepare_statement_lines(totals.working, allowed_rates)
    aging = _age_claims(totals.working)
    text = _render_statement_text(
        patient_id, payer_id, contract, as_of, allowed_rate,
        totals, estimated_patient_due, aging,
    )
    return _RenderedStatement(lines, text)


def _render_statement_text(
    patient_id: str,
    payer_id: str,
    contract: Contract | None,
    as_of: str,
    allowed_rate: int,
    totals: _ClaimTotals,
    estimated_patient_due: int,
    aging: dict[str, int],
) -> str:
    """Render the inherited fixed-width statement without changing its layout."""
    working = totals.working
    total_charges = totals.charges
    total_adjustments = totals.adjustments
    total_payments = totals.payments
    balance = totals.balance
    delinquent = aging["over_90"] > 0

    status_counts: dict[str, int] = {}
    for w in working:
        st = w["status"] or "submitted"
        status_counts[st] = status_counts.get(st, 0) + 1

    by_month: dict[str, list[_WorkingClaim]] = {}
    for w in working:
        by_month.setdefault(w["month"], []).append(w)

    text_out: list[str] = []
    text_out.append("=" * 44)
    text_out.append("PATIENT STATEMENT")
    text_out.append("Account: %s" % patient_id)
    text_out.append("Payer:   %s" % payer_id)
    if contract is not None and contract.effective_date is not None:
        text_out.append("Contract as of %s: %d%% allowed"
                        % (as_of, allowed_rate))
    text_out.append("=" * 44)

    for month in sorted(by_month.keys()):
        text_out.append("")
        text_out.append("Service month %s" % month)
        text_out.append("-" * 44)
        month_charge = 0
        for w in by_month[month]:
            flag = ""
            if w["status"] and w["status"] != "submitted":
                flag = " [%s]" % w["status"]
            text_out.append("  %-14s %8d%s" % (w["id"], w["charge"], flag))
            if w["adjustment"]:
                text_out.append("      adjustment        -%8d" % w["adjustment"])
            if w["paid"]:
                text_out.append("      payer paid        -%8d" % w["paid"])
            elif patient_due := w.get("patient_due"):
                text_out.append("      you may owe (est) %9d" % patient_due)
            month_charge = month_charge + w["charge"]
        text_out.append("  %-14s %8d" % ("month charges", month_charge))

    text_out.append("")
    text_out.append("=" * 44)
    text_out.append("Total charges     %10d" % total_charges)
    text_out.append("Total adjustments %10d" % total_adjustments)
    text_out.append("Payments received %10d" % total_payments)
    text_out.append("Balance due       %10d" % balance)
    if estimated_patient_due:
        text_out.append("Estimated to owe  %10d" % estimated_patient_due)
    if delinquent:
        text_out.append("** account past due: balance over 90 days **")
    if aging["over_90"] or aging["61_90"]:
        text_out.append("Aging  0-30 %d  31-60 %d  61-90 %d  90+ %d"
                        % (aging["0_30"], aging["31_60"], aging["61_90"], aging["over_90"]))
    text_out.append("Claims on statement: %d" % sum(status_counts.values()))
    text_out.append("=" * 44)

    paid_rows = [w for w in working if w["paid"] > 0]
    if paid_rows:
        text_out.append("")
        text_out.append("Payments received")
        text_out.append("-" * 44)
        for w in sorted(paid_rows, key=lambda x: x["service_date"]):
            covered = 0
            if w["charge"]:
                covered = (w["paid"] * 100) // w["charge"]
            text_out.append("  %-14s paid %8d  (%d%% of charge)"
                            % (w["id"], w["paid"], covered))
        text_out.append("  %-14s      %8d" % ("payments total", total_payments))

    text_out.append("")
    text_out.append("Summary by service month")
    text_out.append("-" * 44)
    for month in sorted(by_month.keys()):
        mc = 0
        ma = 0
        for w in by_month[month]:
            mc = mc + w["charge"]
            ma = ma + w["adjustment"]
        text_out.append("  %-10s charges %8d  adjust %8d" % (month, mc, ma))

    messages: list[str] = []
    if balance <= 0:
        messages.append("Your account is paid in full. Thank you.")
    else:
        messages.append("Please remit the balance due by the date on your bill.")
    if delinquent:
        messages.append("Part of your balance is more than 90 days old. "
                        "Please contact billing to avoid further action.")
    if estimated_patient_due and total_payments == 0:
        messages.append("Some claims are still with your insurer; amounts shown "
                        "as estimated may change once they are processed.")
    if any(w["adjustment"] for w in working):
        messages.append("Adjustments reflect discounts or corrections already "
                        "applied to your account.")
    if messages:
        text_out.append("")
        text_out.append("Messages")
        text_out.append("-" * 44)
        for m in messages:
            line = ""
            for word in m.split():
                if len(line) + len(word) + 1 > 40:
                    text_out.append("  " + line)
                    line = word
                else:
                    line = (line + " " + word).strip()
            if line:
                text_out.append("  " + line)

    text_out.append("")
    text_out.append("=" * 44)
    return "\n".join(text_out)


def build_statement(patient_id):
    """Build and persist a statement while retaining inherited edge cases."""
    conn = db.connect()
    try:
        patient = conn.execute(
            "select patient_id, name, mrn, payer_id from patients where patient_id = ?",
            (patient_id,),
        ).fetchone()
        if patient is None:
            conn.close()
            return Statement(patient_id=patient_id, total_charges_cents=0,
                             total_adjustments_cents=0, balance_cents=0, lines=[])
        payer_id = patient["payer_id"]

        totals = _aggregate_claims(conn, patient_id)
        contract, as_of, allowed_rate = _resolve_statement_contract(
            payer_id, totals.newest_service_date,
        )
        allowed_rates = {as_of: allowed_rate}
        for claim in totals.working:
            service_date = claim["service_date"]
            if service_date not in allowed_rates:
                _, _, rate = _resolve_statement_contract(payer_id, service_date)
                allowed_rates[service_date] = rate
        balance = totals.balance
        rendered = _render_statement(
            patient["patient_id"], payer_id, contract, as_of, allowed_rate,
            totals, allowed_rates,
        )

        statement_id = "STMT-" + uuid.uuid4().hex[:12]
        conn.execute(
            "insert into statements (id, patient_id, generated_at, "
            "total_charges_cents, total_adjustments_cents, balance_cents) "
            "values (?, ?, ?, ?, ?, ?)",
            (statement_id, patient_id,
             datetime.utcnow().isoformat(timespec="seconds"),
             totals.charges, totals.adjustments, balance),
        )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass

    stmt = Statement(
        patient_id=patient_id,
        total_charges_cents=totals.charges,
        total_adjustments_cents=totals.adjustments,
        balance_cents=balance,
        lines=rendered.lines,
        statement_id=statement_id,
    )
    stmt.rendered_text = rendered.text
    return stmt
