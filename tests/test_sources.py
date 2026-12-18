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


def test_count_mismatch_drops_names(web, capsys):
    changed = (FIXTURES / "twse_market.json").read_bytes().replace(b"354(11)", b"354(12)")
    limits = collect(DAY, web(MI_INDEX=changed))[0]["twse_limits"]
    assert (limits["up"], limits["up_names"]) == (12, []) and len(limits["down_names"]) == 2
    assert "漲停名單家數不符：算出 11 家，官方 12 家" in capsys.readouterr().err


@pytest.mark.parametrize("day, closed", [((2027, 1, 1), True), ((2027, 2, 2), True), ((2027, 1, 4), False), ((2027, 2, 1), False), ((2027, 1, 5), False)])
def test_holidays(web, day, closed):
    assert is_holiday(date(*day), web()) is closed


def test_settlement_day_with_ex_dividend_limit_down(web):
    """11/18 結算日：近月還是 11 月契約；力銘除權息又跌停，證交所的漲跌欄是 X。"""
    report, _ = collect(date(2026, 11, 18), web(MI_INDEX="twse_market_20261118.json", futDataDown="taifex_price_20261118.csv"))
    assert report["future"] == {"month": "202611", "price": 40025, "change": 14, "pct": 0.03}
    assert report["taiex"] == {"price": 40194.91, "change": 102.8, "pct": 0.26}
    assert report["twse_limits"]["down"] == 4 and len(report["twse_limits"]["down_names"]) == 4
    assert "力銘" in report["twse_limits"]["down_names"]


def test_crash_day(web):
    report, _ = collect(date(2026, 11, 19), web(MI_INDEX="twse_market_20261119.json"))
    assert report["taiex"] == {"price": 38426.89, "change": -1768.02, "pct": -4.4}
    assert report["twse_limits"]["down"] == 128 and len(report["twse_limits"]["down_names"]) == 128


def ticks(*rows):
    import io
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("Daily.csv", "\r\n".join(["成交日期,商品代號,到期月份(週別),成交時間,成交價格,成交數量(B+S)"] + [",".join(r) for r in rows]).encode("cp950"))
    return out.getvalue()


def test_future_volume_counts_only_day_session_of_near_month(web):
    reply = ticks(("20261214", "TX", "202612", "084459", "1", "1000"), ("20261214", "TX", "202612", "084500", "1", "2"),
                  ("20261214", "TX", "202612", "134500", "1", "4"), ("20261214", "TX", "202612", "134501", "1", "1000"),
                  ("20261214", "TX", "202611W4", "100000", "1", "1000"), ("20261214", "TX", "202612/202701", "100000", "1", "1000"),
                  ("20261214", "TX", "202701", "100000", "1", "1000"), ("20261214", "MTX", "202612", "100000", "1", "1000"),
                  ("20261211", "TX", "202612", "100000", "1", "1000"))
    assert collect(DAY, web(Dailydownload=reply))[0]["future_volume"] == 3


def test_future_price_skips_untraded_weekly_and_night(web):
    head = (FIXTURES / "taifex_price.csv").read_bytes().split(b"\r\n")[0].decode("cp950")

    def row(month, price, volume, session):
        return f"2026/12/14,TX,{month},1,1,1,{price},-5,-0.10%,{volume},1,1,1,1,1,1,,{session},,"
    reply = "\r\n".join([head, row("202611", 1, 0, "一般"), row("202612", 2, 9, "盤後"), row("202612W3", 3, 9, "一般"),
                         row("202612", 4, 9, "一般"), row("202701", 5, 9, "一般")]).encode("cp950")
    assert collect(DAY, web(futDataDown=reply))[0]["future"] == {"month": "202612", "price": 4, "change": -5, "pct": -0.1}


def test_turnover_before_the_close_is_rejected(web):
    early = (FIXTURES / "mis_TSE.json").read_bytes().replace(b'"t":"13:33:00"', b'"t":"11:20:05"')
    assert isinstance(collect(DAY, web(mis_ohlc_TSE=early))[1]["twse_turnover"], NoData)


def test_slow_sites_cannot_use_up_the_whole_run(web, monkeypatch):
    """每個網址都逾時的話，總時限一到就放棄剩下的，留時間給警告。"""
    from daily import sources
    clock, calls = [0], []
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])

    def get(url, form=None):
        calls.append(url)
        clock[0] += 102
        raise TimeoutError
    _, failures = collect(DAY, get)
    assert len(failures) == 9 and not any(isinstance(e, NoData) for e in failures.values())
    assert clock[0] <= 720 and "MI_INDEX" in calls[0]  # 加權指數最重要，要排第一個


def test_ex_dividend_stock_has_no_direction(web):
    """除權息當天證交所的漲跌欄是 X、價差 0.00，不能當成平盤。"""
    import json
    reply = json.loads((FIXTURES / "twse_market.json").read_bytes())
    row = next(r for t in reply["tables"] if "每日收盤行情" in (t.get("title") or "") for r in t["data"] if r[0] == "2330")
    row[9], row[10] = "<p>X</p>", "0.00"
    report, _ = collect(DAY, web(MI_INDEX=json.dumps(reply).encode()))
    assert report["ranks"]["value"][0] == ["台積電", None]
    assert report["twse_limits"]["up_names"]  # 沒有鎖住漲跌停，不影響名單


def test_flat_taiex_percent_is_dashes(web):
    """漲跌不到 0.005% 時證交所的漲跌百分比是 "--"，要自己算，不能讓整份日報失敗。"""
    import json
    reply = json.loads((FIXTURES / "twse_market.json").read_bytes())
    row = next(r for t in reply["tables"] if "價格指數(臺灣證券交易所)" in (t.get("title") or "") for r in t["data"] if r[0] == "發行量加權股價指數")
    row[4] = "--"
    report, failures = collect(DAY, web(MI_INDEX=json.dumps(reply).encode()))
    assert "twse_market" not in failures and report["taiex"] == {"price": 37028.17, "change": 213.78, "pct": 0.58}


def test_option_flows_take_only_the_day(web):
    """查一段期間，其他天的列不能蓋掉當天的。"""
    text = (FIXTURES / "taifex_options.csv").read_bytes().decode("cp950")
    head, *rows = text.strip().split("\r\n")
    later = [r.replace("2026/12/14", "2026/12/11").replace(",5243,", ",1,") for r in rows]
    reply = "\r\n".join([head, *rows, *later]).encode("cp950")
    assert collect(DAY, web(optContractsDateDown=reply))[0]["flows"]["option"] == [5243, -5094, 7263]


def test_option_flows_not_published_yet_is_no_data(web):
    text = (FIXTURES / "taifex_options.csv").read_bytes().decode("cp950").replace("2026/12/14", "2026/12/11")
    assert isinstance(collect(DAY, web(optContractsDateDown=text.encode("cp950")))[1]["option_flows"], NoData)


def test_tpex_limit_move_with_comma(web):
    """萬元以上的股票漲跌可以超過 1,000 元，有千分位逗號也要算進漲停名單。"""
    import json
    quotes = json.loads((FIXTURES / "tpex_quotes.json").read_bytes())
    summary = json.loads((FIXTURES / "tpex_summary.json").read_bytes())
    row = next(r for r in quotes["tables"][0]["data"] if len(r[0]) == 4 and r[0][0] != "0" and r[3] == "---")  # 原本沒成交
    row[1], row[2], row[3] = "千金股", "11,000.00", "+1,000.00"
    head = summary["tables"][0]
    i = head["fields"].index("漲停家數")
    head["data"][0][i] = str(int(head["data"][0][i]) + 1)
    report, _ = collect(DAY, web(otc=json.dumps(quotes).encode(), highlight=json.dumps(summary).encode()))
    assert len(report["tpex_limits"]["up_names"]) == 22 and "千金股" in report["tpex_limits"]["up_names"]


def test_future_price_without_day_trades_is_no_data(web):
    head = (FIXTURES / "taifex_price.csv").read_bytes().split(b"\r\n")[0].decode("cp950")
    reply = (head + "\r\n2026/12/14,TX,202612,1,1,1,1,-5,-0.10%,9,1,1,1,1,1,1,,盤後,,").encode("cp950")
    assert isinstance(collect(DAY, web(futDataDown=reply))[1]["future_price"], NoData)


def test_tpex_ex_dividend_locked_limits(web):
    """上櫃除權息股票沒有漲跌數字，改看收盤只剩一邊掛單來辨識漲跌停。"""
    import json
    quotes = json.loads((FIXTURES / "tpex_quotes.json").read_bytes())
    summary = json.loads((FIXTURES / "tpex_summary.json").read_bytes())
    untraded = [r for r in quotes["tables"][0]["data"] if len(r[0]) == 4 and r[0][0] != "0" and r[3] == "---"]
    up_row, down_row, normal_row = untraded[:3]
    up_row[1], up_row[2], up_row[3] = "除息漲停股", "50.00", "除息"
    up_row[10], up_row[11], up_row[12], up_row[13] = "50.00", "120", "0.00", "0"
    down_row[1], down_row[2], down_row[3] = "除權跌停股", "40.00", "除權"
    down_row[10], down_row[11], down_row[12], down_row[13] = "---", "0", "40.00", "85"
    normal_row[1], normal_row[2], normal_row[3] = "除權息正常股", "30.00", "除權息"
    normal_row[10], normal_row[11], normal_row[12], normal_row[13] = "29.95", "10", "30.00", "5"
    head = summary["tables"][0]
    for field in ("漲停家數", "跌停家數"):
        i = head["fields"].index(field)
        head["data"][0][i] = str(int(head["data"][0][i]) + 1)
    report, failures = collect(DAY, web(otc=json.dumps(quotes).encode(), highlight=json.dumps(summary).encode()))
    assert failures == {}
    assert len(report["tpex_limits"]["up_names"]) == 22 and "除息漲停股" in report["tpex_limits"]["up_names"]
    assert len(report["tpex_limits"]["down_names"]) == 6 and "除權跌停股" in report["tpex_limits"]["down_names"]
    assert "除權息正常股" not in report["tpex_limits"]["up_names"] + report["tpex_limits"]["down_names"]


def test_twse_tdr_excluded_from_limits(web):
    """4 碼存託憑證（91xx）漲跌停不算在官方一般股票家數裡，不能混進名單害整份名單被清掉。"""
    import json
    reply = json.loads((FIXTURES / "twse_market.json").read_bytes())
    rows = next(t["data"] for t in reply["tables"] if "每日收盤行情" in (t.get("title") or ""))
    by_code = {r[0]: r for r in rows}
    by_code["9105"][8:11] = ["6.60", "<p style= color:red>+</p>", "0.60"]
    by_code["9103"][8:11] = ["4.50", "<p style= color:green>-</p>", "0.50"]
    by_code["9110"][8:14] = ["2.20", "<p>X</p>", "0.00", "2.20", "10", "--"]
    report, failures = collect(DAY, web(MI_INDEX=json.dumps(reply).encode()))
    assert failures == {}
    assert len(report["twse_limits"]["up_names"]) == 11
    assert len(report["twse_limits"]["down_names"]) == 2
    assert not {"泰金寶-DR", "越南控-DR"} & set(report["twse_limits"]["up_names"])
    assert "美德醫療-DR" not in report["twse_limits"]["down_names"]


def test_tpex_highlight_preserved_when_otc_fails(web):
    """上櫃收盤行情失敗時，櫃買指數和官方漲跌停家數仍要保留。"""
    report, failures = collect(DAY, web(otc=TimeoutError()))
    assert report["otc"] == {"price": 286.98, "change": -3.72, "pct": -1.28}
    assert report["tpex_limits"] == {"up": 21, "down": 5, "up_names": [], "down_names": []}
    assert list(failures) == ["tpex_quotes"] and isinstance(failures["tpex_quotes"], TimeoutError)


def test_option_flows_ignores_other_commodities(web):
    text = (FIXTURES / "taifex_options.csv").read_bytes().decode("cp950")
    head, *rows = text.strip().split("\r\n")
    other = [r.replace("臺指選擇權", "電子選擇權").replace(",5243,", ",99999,") for r in rows]
    reply = "\r\n".join([head, *rows, *other]).encode("cp950")
    assert collect(DAY, web(optContractsDateDown=reply))[0]["flows"]["option"] == [5243, -5094, 7263]
