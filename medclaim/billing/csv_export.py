"""CSV presentation of current statements, separate from legacy text rendering."""

import csv
from io import StringIO

from medclaim.models import Statement


def _format_cents(cents: int) -> str:
    """Format signed integer cents without floating-point rounding."""
    dollars, remainder = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    return f"{sign}{dollars}.{remainder:02d}"


def render_statement_csv(statement: Statement) -> str:
    """Render statement lines and a labelled totals row in dollars and cents."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "claim_id", "service_date", "charge", "is_voided",
        "total_charges", "total_adjustments", "balance",
    ])
    for line in statement.lines:
        writer.writerow([
            line.claim_id, line.service_date, _format_cents(line.charge_cents),
            "true" if line.is_voided else "false", "", "", "",
        ])
    writer.writerow([
        "TOTALS", "", "", "",
        _format_cents(statement.total_charges_cents),
        _format_cents(statement.total_adjustments_cents),
        _format_cents(statement.balance_cents),
    ])
    return output.getvalue()
