import pytest

from dossier_agent import facts

CASES = [
    # a, b, same fact?, contradiction?
    ("Revenue was $210 million in fiscal 2025.", "Revenue was $940 million in fiscal 2025.", False, True),
    ("Revenue was $210 million in fiscal 2024.", "Revenue was $940 million in fiscal 2025.", False, False),
    ("The company has 9 open Sales roles.", "The company has 9 open Legal roles.", False, False),
    ("The company has 9 open Sales roles.", "The company has 3 open Sales roles.", False, True),
    ("Acme appointed Jane Smith as CFO.", "Acme appointed John Jones as CFO.", False, False),
    ("Acme appointed Jane Smith as CFO.", "Acme has appointed Jane Smith as CFO.", True, False),
    ("Acme supports SAP integration.", "Acme does not support SAP integration.", False, True),
    ("Acme serves 10,000 merchants worldwide.", "Acme serves ten thousand merchants worldwide.", True, False),
]


@pytest.mark.parametrize("a,b,same,conflict", CASES)
def test_same_fact_and_contradiction(a, b, same, conflict):
    for x, y in ((a, b), (b, a)):
        assert facts.same_fact(x, y, "Acme") is same
        assert facts.contradicts(x, y, "Acme") is conflict


def test_quote_survives_typography_but_not_rewording():
    page = "We’re proud:\nAcme now has 200 employees — across\nthree offices."
    assert facts.find_quote("We're proud: Acme now has 200 employees - across three offices.", page)
    assert not facts.find_quote("Acme now has 200 staff across three offices.", page)
    assert not facts.find_quote("200", page), "a bare number proves nothing"


@pytest.mark.parametrize("statement,quote,missing", [
    ("Revenue was $938 million, up 22%.", "revenue of $937.5 million, an increase of 22 percent", []),
    ("Acme has 500 employees.", "our growing team", [500]),
    ("Margin was 40%.", "we have 40 offices", [40]),
    ("Acme was founded in 2016.", "founded in 2015", [2016]),
    ("Acme opened 3 offices.", "opened three offices", []),
])
def test_numbers_must_be_in_the_quote(statement, quote, missing):
    assert facts.unsupported_numbers(statement, quote) == missing


def test_filing_tables_in_thousands():
    assert facts.unsupported_numbers("Revenue was $312.5 million.", "Total revenue 312,456", scaled=True) == []
    assert facts.unsupported_numbers("Revenue was $312.5 million.", "Total revenue 312,456") != []


def test_a_date_may_come_from_the_page_but_a_figure_may_not():
    page = "Results for the quarter ended September 30, 2026\nRevenue of $387.2 million, up 25%"
    quote = "Revenue of $387.2 million, up 25%"
    assert facts.only_dates_missing("Revenue was $387.2 million as of September 30, 2026.", page, quote)
    assert not facts.only_dates_missing("Revenue was $412 million as of September 30, 2026.", page, quote)
    assert not facts.only_dates_missing("Revenue was $387.2 million in 2019.", page, quote)
