from datetime import date
from decimal import Decimal

import pytest
from conftest import FIXTURES

from daily.sources import NoData, collect, is_holiday, limit

DAY = date(2026, 12, 14)


def test_matches_ptt(web):
    report, failures = collect(DAY, web())
    assert failures == {}
    assert report["date"] == "2026-12-14"
    assert report["taiex"] == {"price": 37028.17, "change": 213.78, "pct": 0.58}
    assert report["otc"] == {"price": 286.98, "change": -3.72, "pct": -1.28}
    assert (report["taiex_turnover"], report["otc_turnover"]) == (6153.70, 1329.66)
    assert report["future"] == {"month": "202612", "price": 37066, "change": 544, "pct": 1.49}
    assert report["future_volume"] == 62657
    assert report["flows"] == {"stock": [249, -21, 2], "future": [3451, 2340, -2608], "option": [5243, -5094, 7263]}
    assert len(report["position"]) == 60 and report["position"][-1] == ["2026-12-14", -90643]
    twse, tpex = report["twse_limits"], report["tpex_limits"]
    assert (twse["up"], twse["down"], tpex["up"], tpex["down"]) == (11, 2, 21, 5)
    assert set(twse["up_names"]) == {"資通", "中華資安", "奧義賽博-KY創", "訊連", "北極星藥業-KY", "正達", "瑞祺電通", "永邑-KY",
                                     "達運光電", "資拓宏宇", "ABC-KY"}
    assert set(twse["down_names"]) == {"宏旭-KY", "華通"}
    assert len(tpex["up_names"]) == 21 and len(tpex["down_names"]) == 5
    assert report["ranks"]["volume"] == [["主動中信台灣收益", 1], ["群益臺灣加權正2", 1], ["元大台灣50正2", 1],
                                         ["元大台灣50反1", -1], ["主動統一台股增長", 1]]
    assert {n for n, _ in report["ranks"]["value"]} == {"台積電", "聯發科", "南亞", "創意", "欣興"}


@pytest.mark.parametrize("ref, up, want", [("33.2", True, "36.5"), ("33.2", False, "29.9"), ("46", True, "50.6"), ("95", True, "104.5")])
def test_limit_price(ref, up, want):
    assert limit(Decimal(ref), up) == Decimal(want)


def test_closed_day_is_no_data(web):
    get = web(MI_INDEX="twse_closed.json", highlight="tpex_closed.json", futDataDown="taifex_price_closed.csv")
    report, failures = collect(DAY, get)
    for name in ("twse_market", "tpex_market", "future_price"):
        assert isinstance(failures[name], NoData), name
    assert report["taiex"] is None and report["twse_limits"] is None and report["ranks"] is None


def test_yesterday_is_rejected(web):
    stale = (FIXTURES / "mis_TSE.json").read_bytes().replace(b"tse_20261214", b"tse_20261211")
    report, failures = collect(DAY, web(mis_ohlc_TSE=stale))
    assert list(failures) == ["twse_turnover"] and isinstance(failures["twse_turnover"], NoData)
    assert report["taiex_turnover"] is None and report["taiex"]["price"] == 37028.17


def test_every_source_rejects_another_day(web):
    _, failures = collect(date(2026, 12, 15), web())
    assert len(failures) == 9
    assert all(isinstance(e, NoData) for e in failures.values()), failures


def test_error_page_is_not_no_data(web):
    report, failures = collect(DAY, web(futContractsDateDown="taifex_no_data.html", Dailydownload=b"<HTML><title>404</title>", MI_INDEX=b"<html>"))
    assert set(failures) == {"future_flows", "future_volume", "twse_market"}
    assert not any(isinstance(e, NoData) for e in failures.values())
    assert report["future"]["price"] == 37066 and report["flows"]["future"] is None


def test_dropped_connection_is_not_no_data(web):
    _, failures = collect(DAY, web(BFI82U=ConnectionResetError()))
    assert list(failures) == ["stock_flows"] and not isinstance(failures["stock_flows"], NoData)


def test_count_mismatch_drops_names(web):
    changed = (FIXTURES / "twse_market.json").read_bytes().replace(b"354(11)", b"354(12)")
    limits = collect(DAY, web(MI_INDEX=changed))[0]["twse_limits"]
    assert (limits["up"], limits["up_names"]) == (12, []) and len(limits["down_names"]) == 2


@pytest.mark.parametrize("day, closed", [((2027, 1, 1), True), ((2027, 2, 2), True), ((2027, 1, 4), False), ((2027, 2, 1), False), ((2027, 1, 5), False)])
def test_holidays(web, day, closed):
    assert is_holiday(date(*day), web()) is closed
