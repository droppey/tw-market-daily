"""測試這台機器抓不抓得到日報要的資料，並跟 2026-12-14 的 PTT 盤後日報比對。只用標準函式庫，不推播。"""
import csv
import io
import json
import ssl
import sys
import time
import urllib.parse
import urllib.request
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

DAY = "2026/12/14"
D = DAY.replace("/", "")
TWSE = "https://www.twse.com.tw/rwd/zh"
TPEX = "https://www.tpex.org.tw/www/zh-tw/afterTrading"
TAIFEX = "https://www.taifex.com.tw/cht/3"
CTX = ssl.create_default_context()
CTX.verify_flags &= ~ssl.VERIFY_X509_STRICT  # 台灣交易所的憑證缺一個欄位，Python 3.13 起的嚴格模式會拒絕；憑證鏈和網域照樣驗證


def get(url: str, form: dict | None = None) -> bytes:
    time.sleep(2)
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
        return r.read()


def n(s) -> Decimal:
    return Decimal(str(s).replace(",", "").strip())


def rows(table: dict) -> list[dict]:
    fields = [f.strip() for f in table["fields"]]
    return [dict(zip(fields, r)) for r in table["data"]]


def limit(ref: Decimal, up: bool) -> Decimal:
    """漲停價往下、跌停價往上，取到合法的升降單位。"""
    raw = ref * (Decimal("1.1") if up else Decimal("0.9"))
    tick = next(Decimal(t) for top, t in ((10, "0.01"), (50, "0.05"), (100, "0.1"), (500, "0.5"), (1000, "1"), (10**9, "5")) if raw < top)
    return (raw / tick).to_integral_value(ROUND_FLOOR if up else ROUND_CEILING) * tick


def at_limit(stocks: list[tuple[str, str, str, Decimal]]) -> tuple[list[str], list[str]]:
    up, down = [], []
    for code, name, close, change in stocks:
        if len(code) != 4 or code[0] == "0" or not close[:1].isdigit() or not change:
            continue
        ref = n(close) - change
        if n(close) == limit(ref, change > 0):
            (up if change > 0 else down).append(name.strip())
    return up, down


def twse_market() -> dict:
    t = json.loads(get(f"{TWSE}/afterTrading/MI_INDEX?date={D}&type=ALL&response=json"))["tables"]
    find = lambda word: rows(next(x for x in t if word in (x.get("title") or "")))
    index = next(r for r in find("價格指數(臺灣證券交易所)") if r["指數"] == "發行量加權股價指數")
    quotes = find("每日收盤行情")
    sign = lambda r: -1 if "green" in r["漲跌(+/-)"] else 1 if "red" in r["漲跌(+/-)"] else 0
    up, down = at_limit([(r["證券代號"], r["證券名稱"], r["收盤價"], sign(r) * n(r["漲跌價差"])) for r in quotes])
    total = {r["成交統計"]: r["成交金額(元)"] for r in find("大盤統計資訊")}
    top = lambda col: [r["證券名稱"].strip() for r in sorted(quotes, key=lambda r: -n(r[col]))[:5]]
    return {"加權指數": index["收盤指數"], "漲跌": sign(index) * n(index["漲跌點數"]), "成交統計": list(total.items())[-3:],
            "漲停": up, "跌停": down, "官方漲跌停": [r["股票"] for r in find("漲跌證券數")[:2]],
            "成交值": top("成交金額"), "成交量": top("成交股數")}


def twse_flows() -> dict:
    r = json.loads(get(f"{TWSE}/fund/BFI82U?type=day&dayDate={D}&response=json"))
    return {x["單位名稱"]: round(n(x["買賣差額"]) / 10**8, 2) for x in rows(r)}


def twse_margin() -> list:
    r = json.loads(get(f"{TWSE}/marginTrading/MI_MARGN?date={D}&selectType=MS&response=json"))
    return r["tables"][0]["data"]


def tpex_market() -> dict:
    s = rows(json.loads(get(f"{TPEX}/highlight?date={DAY}&response=json"))["tables"][0])[0]
    quotes = rows(json.loads(get(f"{TPEX}/otc?date={DAY}&type=EW&response=json"))["tables"][0])
    ok = [r for r in quotes if r["漲跌"].strip().lstrip("+-").replace(".", "").isdigit()]
    up, down = at_limit([(r["代號"], r["名稱"], r["收盤"], n(r["漲跌"])) for r in ok])
    day = [r for r in rows(json.loads(get(f"{TPEX}/tradingIndex?date={DAY}&response=json"))["tables"][0]) if r["日期"].endswith(DAY[5:])]
    return {"櫃買指數": s["收市指數"], "漲跌": s["指數漲跌"], "成交百萬": s["本日總成交值(佰萬元)"], "日成交": day,
            "漲停": up, "跌停": down, "官方漲跌停": (s["漲停家數"], s["跌停家數"])}


def taifex(page: str, commodity: str = "") -> list[dict]:
    key = {"commodity_id": commodity, "down_type": "1"} if page == "futDataDown" else {"commodityId": commodity}
    body = get(f"{TAIFEX}/{page}", {"queryStartDate": DAY, "queryEndDate": DAY} | key).decode("cp950", "replace")
    return list(csv.DictReader(io.StringIO(body)))


def future() -> dict:
    tx = [r for r in taifex("futDataDown", "TX") if r["交易時段"] == "一般" and len(r["到期月份(週別)"].strip()) == 6]
    return {k: tx[0][k] for k in ("到期月份(週別)", "收盤價", "漲跌價", "漲跌%", "成交量")}


def future_flows() -> dict:
    r = taifex("futContractsDateDown")
    f = {x["商品名稱"]: x for x in r if x["身份別"].startswith("外資")}
    net = sum(n(f[k]["多空未平倉口數淨額"]) / w for k, w in (("臺股期貨", 1), ("小型臺指期貨", 4), ("微型臺指期貨", 20)))
    return {"交易淨額": {x["身份別"]: x["多空交易口數淨額"] for x in r if x["商品名稱"] == "臺股期貨"}, "外資留倉淨額": round(net)}


def option_flows() -> dict:
    return {x["身份別"]: x["多空交易口數淨額"] for x in taifex("optContractsDateDown", "TXO")}


def finmind() -> list:
    q = urllib.parse.urlencode({"dataset": "TaiwanFuturesInstitutionalInvestors", "data_id": "TX", "start_date": "2026-12-14", "end_date": "2026-12-14"})
    return [(x["institutional_investors"], x["long_open_interest_balance_volume"] - x["short_open_interest_balance_volume"])
            for x in json.loads(get(f"https://api.finmindtrade.com/api/v4/data?{q}"))["data"]]


assert (limit(Decimal("33.2"), True), limit(Decimal("33.2"), False)) == (Decimal("36.5"), Decimal("29.9"))
assert limit(Decimal("46"), True) == Decimal("50.6")  # 跨過 50 元，升降單位變大
failed = 0
for source in (twse_market, twse_flows, twse_margin, tpex_market, future, future_flows, option_flows, finmind):
    start = time.time()
    try:
        out = source()
        assert out, "沒有資料"
        print(f"通過 {source.__name__}（{time.time() - start:.0f} 秒）\n     {out}")
    except Exception as e:  # 一個來源壞掉，其他的還是要測
        failed += 1
        print(f"失敗 {source.__name__}：{e!r}"[:400])
sys.exit(failed)
