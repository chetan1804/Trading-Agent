import pytest
from trading.market.symbols import InvalidSymbolError, Symbol, normalize_symbol, parse_symbol


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("RELIANCE.NS", Symbol("RELIANCE", "NSE")),
        (" reliance.ns ", Symbol("RELIANCE", "NSE")),
        ("RELIANCE.BO", Symbol("RELIANCE", "BSE")),
        ("M&M.NS", Symbol("M&M", "NSE")),
        ("bajaj-auto.bo", Symbol("BAJAJ-AUTO", "BSE")),
        ("500325.BO", Symbol("500325", "BSE")),
        ("DEMO", Symbol("DEMO", None)),
    ],
)
def test_parses_exchange_and_bare_symbols(text: str, expected: Symbol) -> None:
    assert parse_symbol(text) == expected


def test_normalizes_to_the_canonical_form() -> None:
    assert normalize_symbol(" tcs.ns") == "TCS.NS"
    assert normalize_symbol("demo") == "DEMO"
    assert parse_symbol("INFY.BO").is_listed
    assert not parse_symbol("DEMO").is_listed


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "must not be empty"),
        ("   ", "must not be empty"),
        ("RELIANCE.XX", "unknown exchange suffix"),
        ("RELIANCE.NSE", "unknown exchange suffix"),
        (".NS", "not a valid ticker"),
        ("RE LIANCE.NS", "not a valid ticker"),
        ("RELIANCE.NS.NS", "not a valid ticker"),
        ("^NSEI", "not a valid ticker"),
        ("-ABC.NS", "not a valid ticker"),
        ("A" * 21 + ".NS", "not a valid ticker"),
    ],
)
def test_rejects_invalid_symbols(text: str, message: str) -> None:
    with pytest.raises(InvalidSymbolError, match=message):
        parse_symbol(text)
