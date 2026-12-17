from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ticker_watch.models import InstrumentConfig
from ticker_watch.tencent_provider import TencentProvider, parse_response, tencent_code

# Rows captured from the live endpoint (2026-12-17), trimmed to the fields the parser reads.
HK_ROW = (
    'v_r_hk00700="100~腾讯控股~00700~340.200~342.400~340.000~5007411.0~0~0~340.200~0~0~0~0~0~0~0~0~0'
    "~340.200~0~0~0~0~0~0~0~0~0~5007411.0~2026/12/17 10:53:11~-2.200~-0.64~342.200~337.600~340.200"
    "~5007411.0~1701595118.188~0~12.42~~0~0~1.34~30926.0788~30926.0788~TENCENT~1.56~633.700~333.000"
    "~1.19~16.77~0~0~0~0~0~11.25~2.19~0.06~100~-42.70~-2.63~GP~19.38~10.24~-0.47~-2.35~-24.67"
    '~9090558139.00~9090558139.00~11.20~5.316~339.820~-30.30~HKD~1~30";'
)
US_ROW = (
    'v_usNVDA="200~英伟达~NVDA.OQ~123.28~119.22~121.57~313009179~0~0~124.78~400~0~0~0~0~0~0~0~0~124.79'
    "~600~0~0~0~0~0~0~0~0~~2026-12-16 16:00:01~4.06~3.41~124.44~118.25~USD~313009179~38082454232~1.30"
    '~13.24~~25.16~~5.19~28407.03166~29587.20000~Nvidia Corporation~9.31~242.98~118.25";'
)
INDEX_ROW = (
    'v_r_hkHSI="100~恒生指数~HSI~21867.350~21956.810~21842.300~6283105.4528~0~0~21867.350~0~0~0~0~0~0'
    "~0~0~0~21867.350~0~0~0~0~0~0~0~0~0~0.0~2026/12/17 10:54:23~-89.460~-0.41~21928.180~21757.250"
    '~21867.350~6283105.4528~6283105.453~0~0~~0~0~0.78~0~0~Hang Seng Index~0~28056.100~21714.370";'
)
GOLD_ROW = 'v_hf_XAU="3672.22,0.39,3672.22,3672.57,3684.64,3652.91,10:52:00,3658.00,3659.00,0,0,0,2026-12-17,伦敦金（现货黄金）";'
COMEX_ROW = 'v_hf_GC="3692.66,1.48,3691.00,3691.40,3704.00,3671.00,10:53:03,3638.80,3675.70,0,2,1,2026-12-17,纽约黄金";'


class StubProvider(TencentProvider):
    def __init__(self, response: str | Exception) -> None:
        super().__init__()
        self.response = response
        self.requests: list[list[str]] = []

    def _get(self, codes: list[str]) -> str:
        self.requests.append(codes)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.parametrize(
    ("symbol", "type_", "code"),
    [
        ("0700.HK", "hk", "r_hk00700"),
        ("80700.HK", "hk", "r_hk80700"),
        ("NVDA", "us", "usNVDA"),
        ("BRK-B", "us", "usBRK.B"),
        ("^HSI", "index", "r_hkHSI"),
        ("^GSPC", "index", "us.INX"),
        ("XAUUSD", "commodity", "hf_XAU"),
        ("GC=F", "commodity", "hf_GC"),
        ("BTC-USD", "crypto", None),
        ("^N225", "index", None),
        ("ZC=F", "commodity", None),
    ],
)
def test_symbol_mapping(symbol: str, type_: str, code: str | None) -> None:
    assert tencent_code(InstrumentConfig(symbol=symbol, type=type_)) == code


def test_parse_response_drops_empty_and_unknown_rows() -> None:
    bodies = parse_response(GOLD_ROW + '\nv_hf_ZZZ="";\nv_pv_none_match="1";\n' + US_ROW)

    assert set(bodies) == {"hf_XAU", "usNVDA", "pv_none_match"}


def test_fetch_quotes_parses_every_asset_class_in_one_request() -> None:
    provider = StubProvider("\n".join([HK_ROW, US_ROW, INDEX_ROW, GOLD_ROW, COMEX_ROW]))

    quotes = provider.fetch_quotes(
        [
            InstrumentConfig(symbol="0700.HK", type="hk"),
            InstrumentConfig(symbol="NVDA", type="us", name="NVIDIA"),
            InstrumentConfig(symbol="^HSI", type="index"),
            InstrumentConfig(symbol="XAUUSD", type="commodity"),
            InstrumentConfig(symbol="GC=F", type="commodity"),
        ]
    )
    tencent, nvda, hsi, gold, comex = quotes

    assert provider.requests == [["r_hk00700", "usNVDA", "r_hkHSI", "hf_XAU", "hf_GC"]]
    assert all(quote.error is None and quote.source == "tencent" for quote in quotes)

    assert (tencent.price, tencent.previous_close, tencent.currency) == (340.2, 342.4, "HKD")
    assert tencent.change == pytest.approx(-2.2)
    assert tencent.change_percent == pytest.approx(-0.6425, abs=1e-3)
    assert tencent.name == "TENCENT"
    # Exchange stamps are Hong Kong time.
    assert tencent.quote_time == datetime(2026, 12, 17, 2, 53, 11, tzinfo=timezone.utc)

    assert (nvda.price, nvda.currency, nvda.name) == (123.28, "USD", "NVIDIA")
    assert nvda.change_percent == pytest.approx(3.405, abs=1e-3)
    # US stamps are New York time (EST in December).
    assert nvda.quote_time == datetime(2026, 12, 16, 21, 0, 1, tzinfo=timezone.utc)

    assert (hsi.price, hsi.currency, hsi.name) == (21867.35, "HKD", "Hang Seng")

    assert (gold.price, gold.previous_close, gold.currency) == (3672.22, 3658.0, "USD")
    assert gold.change == pytest.approx(14.22)
    assert gold.change_percent == pytest.approx(0.3887, abs=1e-3)
    assert gold.name == "Gold Spot"
    # Commodity stamps are Beijing time.
    assert gold.quote_time == datetime(2026, 12, 17, 2, 52, 0, tzinfo=timezone.utc)

    assert comex.price == 3692.66
    assert comex.name == "Gold COMEX"


def test_missing_and_unsupported_symbols_become_error_rows() -> None:
    provider = StubProvider(GOLD_ROW)

    quotes = provider.fetch_quotes(
        [
            InstrumentConfig(symbol="XAUUSD", type="commodity"),
            InstrumentConfig(symbol="9999.HK", type="hk"),
            InstrumentConfig(symbol="BTC-USD", type="crypto"),
        ]
    )

    assert quotes[0].error is None
    assert quotes[1].error == "No data returned"
    assert quotes[1].market_state == "ERROR"
    assert quotes[2].error == "not available from tencent"
    # The unsupported symbol is never sent.
    assert provider.requests == [["hf_XAU", "r_hk09999"]]


def test_network_failure_marks_every_symbol() -> None:
    provider = StubProvider(TimeoutError("timed out"))

    quotes = provider.fetch_quotes(
        [InstrumentConfig(symbol="0700.HK", type="hk"), InstrumentConfig(symbol="NVDA", type="us")]
    )

    assert [quote.error for quote in quotes] == ["timed out", "timed out"]
    assert all(quote.price is None for quote in quotes)


def test_suspended_or_garbled_rows_are_errors_not_zero_prices() -> None:
    zero_price = HK_ROW.replace("~340.200~342.400~340.000~", "~0.000~342.400~0.000~", 1)
    provider = StubProvider(zero_price + '\nv_usNVDA="200~x~NVDA";')

    quotes = provider.fetch_quotes(
        [InstrumentConfig(symbol="0700.HK", type="hk"), InstrumentConfig(symbol="NVDA", type="us")]
    )

    assert [quote.error for quote in quotes] == ["No data returned", "No data returned"]


def test_large_watchlists_are_split_into_batches() -> None:
    provider = StubProvider("")
    items = [InstrumentConfig(symbol=f"{index:04d}.HK", type="hk") for index in range(1, 131)]

    quotes = provider.fetch_quotes(items)

    assert [len(batch) for batch in provider.requests] == [60, 60, 10]
    assert len(quotes) == 130
