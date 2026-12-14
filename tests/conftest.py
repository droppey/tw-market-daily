from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
# 網址裡的關鍵字 → 2026-12-14 的原始回應
REPLIES = {
    "MI_INDEX": "twse_market.json", "BFI82U": "twse_flows.json", "mis_ohlc_TSE": "mis_TSE.json", "mis_ohlc_OTC": "mis_OTC.json",
    "highlight": "tpex_summary.json", "otc?": "tpex_quotes.json", "futDataDown": "taifex_price.csv",
    "futContractsDateDown": "taifex_futures.csv", "optContractsDateDown": "taifex_options.csv",
    "Dailydownload": "taifex_ticks.zip", "holidaySchedule": "holidays_2027.json",
}


@pytest.fixture
def web():
    """假的 net.get。web(MI_INDEX=...) 可以換掉一個回應：檔名、bytes 或例外。"""
    def make(**changes):
        def get(url, form=None):
            key = next(k for k in REPLIES if k in url)
            reply = changes.get(key.rstrip("?"), REPLIES[key])
            if isinstance(reply, Exception):
                raise reply
            return reply if isinstance(reply, bytes) else (FIXTURES / reply).read_bytes()
        return get
    return make


@pytest.fixture
def report(web):
    from datetime import date

    from daily.sources import collect
    return collect(date(2026, 12, 14), web())[0] | {"time": "18:17"}
