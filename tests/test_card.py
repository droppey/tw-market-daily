import json
import traceback

import pytest
import requests

from daily import card

URL = "https://discord.example/api/webhooks/123/SECRET-TOKEN"


def texts(message):
    return [c["content"] for c in message["components"][0]["components"] if c["type"] == 10]


def test_full_message(report):
    parts = texts(card.message(report))
    text = "\n".join(parts)
    assert "漲停 11 家、跌停 2 家" in text and "漲停 21 家、跌停 5 家" in text
    assert "宏旭-KY、華通" in text and "力旺" not in text  # 上櫃只寫家數，名單在網頁
    assert "▼ 元大台灣50反1" in text
    assert "?d=2026-12-14" in text
    assert "買超" not in text and "37,028" not in text  # 使用者不要摘要標題
    assert card.message(report)["components"][0]["components"][0]["type"] == 12  # 第一個就是圖


def test_page_shows_every_number(report):
    html = card.page(report)
    for s in ("37,028.17", "213.78", "+0.58%", "6,153.70 億", "台指期 12 月", "37,066", "62,657 口", "286.98", "−1.28%", "1,329.66 億",
              "+249", "−21", "+3,451", "−5,094", "淨空單 9.1 萬口", "比前一天減少 5,615 口", "12/14（一）"):
        assert s in html, s


def test_missing_items(report):
    for key in ("otc", "taiex_turnover", "future", "future_volume", "position", "tpex_limits", "twse_limits", "ranks"):
        report[key] = None
    report["flows"]["option"] = None
    html, text = card.page(report), "\n".join(texts(card.message(report)))
    assert "None" not in html + text
    assert html.count("還沒抓到") >= 4 and text.count("還沒抓到") == 3


def test_crash_day_fits(report):
    report["twse_limits"] = {"up": 0, "down": 400, "up_names": [], "down_names": ["測試股份名稱"] * 400}
    message = card.message(report)
    assert sum(map(len, texts(message))) < 4000
    assert "等 400 檔" in "\n".join(texts(message))
    assert len(message["attachments"][0]["description"]) <= 1024


def test_names_are_escaped(report):
    report["ranks"]["value"][0] = ["國巨*", 1]
    report["twse_limits"]["down_names"] = ["國巨*"]
    text = "\n".join(texts(card.message(report)))
    assert text.count(r"國巨\*") == 2


def test_ex_dividend_stock_is_not_flat(report):
    report["ranks"]["value"][0] = ["台積電", None]
    assert "台積電（不比價）" in "\n".join(texts(card.message(report)))


def test_hidden_names_are_explained(report):
    report["twse_limits"]["down_names"] = []
    text = "\n".join(texts(card.message(report)))
    assert "跌停：名單跟官方家數對不上，不列" in text and "資通" in text


def test_position_flips(report):
    report["position"] = [["2026-12-11", -300], ["2026-12-14", 500]]
    html = card.page(report)
    assert "淨多單 500 口" in html and "前一天是淨空單 300 口" in html


class Reply:
    def __init__(self, status, headers=None):
        self.status_code, self.ok, self.text = status, status < 400, "{}"
        if headers is not None:
            self.headers = headers


@pytest.mark.parametrize("outcome, tries", [(requests.ConnectionError(f"Max retries: {URL}"), 3), (Reply(503), 3), (Reply(404), 1),
                                            (requests.ReadTimeout(URL), 1)])  # 逾時可能已經送到，不馬上重送
def test_errors_hide_webhook(monkeypatch, outcome, tries):
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(card.requests, "post", post)
    monkeypatch.setattr(card.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError) as e:
        card.send(URL, card.alert("測試"), None)
    assert "SECRET" not in "".join(traceback.format_exception(e.value))
    assert len(calls) == tries


def test_send_retries_then_succeeds(monkeypatch, report):
    replies, sent = [Reply(429), Reply(200)], []
    monkeypatch.setattr(card.requests, "post", lambda url, **kw: (sent.append(kw), replies.pop(0))[1])
    monkeypatch.setattr(card.time, "sleep", lambda s: None)
    card.send(URL, card.message(report), b"png")
    assert len(sent) == 2 and sent[1]["files"]["files[0]"][1] == b"png"
    assert json.loads(sent[1]["files"]["payload_json"][1])["flags"] == 1 << 15


def test_draw_gives_a_png(report):
    assert card.draw(report)[:4] == b"\x89PNG"


def test_position_with_one_day(report):
    report["position"] = [["2026-12-14", -500]]
    assert "淨空單 500 口" in card.page(report)


def test_contracts_half_up():
    assert card.contracts(92500) == "9.3 萬口"
    assert card.contracts(-92500) == "9.3 萬口"
    assert card.contracts(10000) == "1.0 萬口"
    assert card.contracts(9999) == "9,999 口"


def test_send_honors_retry_after(monkeypatch, report):
    replies = [Reply(429, {"Retry-After": "12.5"}), Reply(429, {"Retry-After": "180"}), Reply(200)]
    waits = []
    monkeypatch.setattr(card.requests, "post", lambda url, **kw: replies.pop(0))
    monkeypatch.setattr(card.time, "sleep", waits.append)
    card.send(URL, card.message(report), b"png")
    assert waits == [12.5, 60.0]


def test_send_invalid_retry_after_falls_back(monkeypatch, report):
    replies = [Reply(429, {"Retry-After": "not-a-number"}), Reply(200)]
    waits = []
    monkeypatch.setattr(card.requests, "post", lambda url, **kw: replies.pop(0))
    monkeypatch.setattr(card.time, "sleep", waits.append)
    card.send(URL, card.message(report), b"png")
    assert waits == [5]
