import re

from benchmarks.query_contracts import QUERY_CONTRACTS, contracts_by_name


def test_member3_defines_six_stable_query_contracts() -> None:
    names = [contract.name for contract in QUERY_CONTRACTS]

    assert names == [
        "q1_request_search",
        "q2_agency_category_counts",
        "q3_median_close_time",
        "q4_borough_counts",
        "q5_radius_search",
        "q6_monthly_volume",
    ]
    assert len(contracts_by_name()) == 6


def test_query_contracts_are_read_only_and_parameterized() -> None:
    for contract in QUERY_CONTRACTS:
        normalized = contract.sql.lstrip().upper()
        assert normalized.startswith(("SELECT", "WITH NEARBY AS ("))
        assert ";" not in contract.sql
        assert set(re.findall(r"%\((\w+)\)s", contract.sql)) == contract.parameters.keys()
