import pytest

from medclaim.billing import contracts


@pytest.mark.parametrize(
    ("service_date", "rate"),
    [("2023-12-28", 80), ("2023-12-31", 80), ("2024-01-01", 70)],
)
def test_resolution_uses_service_date(client: str, service_date: str, rate: int) -> None:
    contract = contracts.resolve_contract("BCBS-001", service_date)
    assert contract is not None
    assert contract.rate_pct == rate


def test_resolution_without_applicable_contract(client: str) -> None:
    assert contracts.resolve_contract("BCBS-001", "2022-12-31") is None
    assert contracts.resolve_contract("NO-CONTRACT", "2024-06-15") is None


def test_current_bcbs_rate(client):
    # current-period (2024) BCBS claims resolve to 70%.
    c = contracts.resolve_contract("BCBS-001", "2024-06-15")
    assert c.rate_pct == 70


def test_aetna_rate(client):
    c = contracts.resolve_contract("AETNA-002", "2024-06-15")
    assert c.rate_pct == 75


def test_uhc_rate(client):
    c = contracts.resolve_contract("UHC-003", "2024-06-15")
    assert c.rate_pct == 85


def test_contract_for_date_matches_resolve_in_current_period(client):
    # inside the current period the two lookups agree, so statements are correct.
    for payer in ("BCBS-001", "AETNA-002", "UHC-003"):
        a = contracts.resolve_contract(payer, "2024-06-15").rate_pct
        b = contracts.contract_for_date(payer, "2024-06-15").rate_pct
        assert a == b
