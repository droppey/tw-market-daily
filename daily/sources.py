"""抓一天的資料，整理成一份日報。每個來源都要核對日期：沒有當天的資料就丟 NoData，格式不對就丟其他例外。"""
import csv
import io
import json
import sys
import time
import zipfile
from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from daily import net

TWSE = "https://www.twse.com.tw/rwd/zh"
MIS = "https://mis.twse.com.tw/stock/data"
TPEX = "https://www.tpex.org.tw/www/zh-tw/afterTrading"
TAIFEX = "https://www.taifex.com.tw/cht/3"
TICKS = "https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV"
INVESTORS = ("外資及陸資", "投信", "自營商")  # 日報裡的固定順序
TIME_LIMIT = 600  # 秒。三家網站都連不上時，要留時間推警告；daily.yml 的上限是 25 分鐘
Get = Callable[..., bytes]


class NoData(Exception):
    """網站正常，但沒有這一天的資料。"""


def _n(s) -> Decimal:
    return Decimal(str(s).replace(",", "").strip())


def _rounded(x: Decimal, unit: str) -> Decimal:
    return x.quantize(Decimal(unit), ROUND_HALF_UP)


def _rows(table: dict) -> list[dict]:
    fields = [f.strip() for f in table["fields"]]
    return [dict(zip(fields, r)) for r in table["data"]]


def _json(body: bytes, day: date) -> dict:
    """證交所和櫃買中心的回應。沒有資料時 stat 是一句中文。"""
    reply = json.loads(body)
    if reply["stat"].lower() != "ok":
        if "沒有符合條件" in reply["stat"] or "查無資料" in reply["stat"]:
            raise NoData(reply["stat"])
        raise ValueError(reply["stat"])
    if reply["date"] != f"{day:%Y%m%d}":
        raise NoData(f"給的是 {reply['date']}")
    return reply


def _taifex(get: Get, page: str, start: date, end: date, **form) -> list[dict]:
    body = get(f"{TAIFEX}/{page}", {"queryStartDate": f"{start:%Y/%m/%d}", "queryEndDate": f"{end:%Y/%m/%d}", **form})
    text = body.decode("cp950", "replace")
    if not text.startswith(("日期,", "交易日期,")):  # 查單日沒有資料或出錯時，回的是一般網頁
        raise ValueError("期交所回的不是 CSV")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not any((r.get("日期") or r.get("交易日期")) == f"{end:%Y/%m/%d}" for r in rows):
        raise NoData("期交所還沒有這一天")
    return rows


def limit(ref: Decimal, up: bool) -> Decimal:
    """漲停價往下、跌停價往上，取到合法的升降單位。"""
    raw = ref * (Decimal("1.1") if up else Decimal("0.9"))
    ticks = ((10, "0.01"), (50, "0.05"), (100, "0.1"), (500, "0.5"), (1000, "1"), (float("inf"), "5"))
    tick = next(Decimal(t) for top, t in ticks if raw < top)
    return (raw / tick).to_integral_value(ROUND_FLOOR if up else ROUND_CEILING) * tick


def _is_ordinary(code: str) -> bool:
    code = code.strip()
    return len(code) == 4 and code[0] != "0" and not code.startswith("91")  # 只算一般股票，不算 ETF、權證、TDR


def _is_number(s: str) -> bool:
    return s.strip().lstrip("+-").replace(".", "").replace(",", "").isdigit()


def _empty_quote(price: str) -> bool:
    p = price.strip()
    return not _is_number(p) or _n(p) == 0


def _limits(stocks: list[tuple[str, str, str, Decimal]], up: int, down: int, names: dict[bool, list[str]], market: str = "") -> dict:
    """stocks 是（代號, 名稱, 收盤, 漲跌）。names 是不用算就知道的漲停（True）和跌停（False）。
    家數用官方的；名單對不上官方家數，就不列名單。"""
    for code, name, close, change in stocks:
        if not _is_ordinary(code) or not change:
            continue
        rising = change > 0
        if _n(close) == limit(_n(close) - change, rising):
            names[rising].append(name.strip())

    def checked(label: str, found: list[str], official: int) -> list[str]:
        if len(found) != official:
            print(f"{market}{label}名單家數不符：算出 {len(found)} 家，官方 {official} 家", file=sys.stderr)
            return []
        return found

    return {"up": up, "down": down,
            "up_names": checked("漲停", names[True], up),
            "down_names": checked("跌停", names[False], down)}


def _twse_market(day: date, get: Get) -> dict:
    tables = _json(get(f"{TWSE}/afterTrading/MI_INDEX?date={day:%Y%m%d}&type=ALLBUT0999&response=json"), day)["tables"]

    def find(title: str) -> list[dict]:
        return _rows(next(t for t in tables if title in (t.get("title") or "")))

    def sign(r: dict) -> int | None:
        if "X" in r["漲跌(+/-)"]:  # 不比價：除權息、新上市、恢復交易，沒有漲跌可看
            return None
        return 1 if "red" in r["漲跌(+/-)"] else -1 if "green" in r["漲跌(+/-)"] else 0

    index = next(r for r in find("價格指數(臺灣證券交易所)") if r["指數"] == "發行量加權股價指數")
    quotes = find("每日收盤行情")
    up, down = (int(r["股票"].split("(")[1].strip().rstrip(")").replace(",", "")) for r in find("漲跌證券數合計")[:2])
    stocks = [(r["證券代號"], r["證券名稱"], r["收盤價"], sign(r) * _n(r["漲跌價差"])) for r in quotes if sign(r)]
    # 不比價的股票沒有參考價，改看收盤時是不是只剩一邊掛單
    unpriced = [r for r in quotes if sign(r) is None and _is_ordinary(r["證券代號"])]
    locked = {rising: [r["證券名稱"].strip() for r in unpriced if r[empty] == "--" and r[other] == r["收盤價"] != "--"]
              for rising, empty, other in ((True, "最後揭示賣價", "最後揭示買價"), (False, "最後揭示買價", "最後揭示賣價"))}

    def top(column: str) -> list[list]:
        return [[r["證券名稱"].strip(), sign(r)] for r in sorted(quotes, key=lambda r: -_n(r[column]))[:5]]

    price, change = _n(index["收盤指數"]), sign(index) * _n(index["漲跌點數"])
    pct = index["漲跌百分比(%)"].strip()  # 漲跌不到 0.005% 時證交所給 "--"
    pct = _n(pct) if pct != "--" else _rounded(change / (price - change) * 100, "0.01")
    return {"taiex": {"price": float(price), "change": float(change), "pct": float(pct)},
            "twse_limits": _limits(stocks, up, down, locked, "上市"),
            "ranks": {"value": top("成交金額"), "volume": top("成交股數")}}


def _turnover(market: str, day: date, get: Get) -> float:
    """盤中累計成交金額（億元），不含盤後定價和鉅額，跟看盤軟體和 PTT 一樣。這個網址只有最近一個交易日。"""
    reply = json.loads(get(f"{MIS}/mis_ohlc_{market}.txt"))
    if reply["staticObj"]["key"] != f"{market.lower()}_{day:%Y%m%d}":
        raise NoData(f"給的是 {reply['staticObj']['key']}")
    if reply["infoArray"][0]["t"] < "13:30:00":
        raise NoData("還沒收盤")
    return float((_n(reply["staticObj"]["tz"]) / 10**8).quantize(Decimal("0.01"), ROUND_FLOOR))  # PTT 是捨去


def _stock_flows(day: date, get: Get) -> dict:
    rows = _rows(_json(get(f"{TWSE}/fund/BFI82U?type=day&dayDate={day:%Y%m%d}&response=json"), day))
    net = {r["單位名稱"]: _n(r["買賣差額"]) / 10**8 for r in rows}
    values = (net["外資及陸資(不含外資自營商)"], net["投信"], net["自營商(自行買賣)"] + net["自營商(避險)"])
    return {"stock": [int(_rounded(v, "1")) for v in values]}


def _tpex_summary(day: date, get: Get) -> dict:
    s = _rows(_json(get(f"{TPEX}/highlight?date={day:%Y/%m/%d}&response=json"), day)["tables"][0])[0]
    price, change = _n(s["收市指數"]), _n(s["指數漲跌"])
    up, down = int(_n(s["漲停家數"])), int(_n(s["跌停家數"]))
    return {"otc": {"price": float(price), "change": float(change), "pct": float(_rounded(change / (price - change) * 100, "0.01"))},
            "tpex_limits": {"up": up, "down": down, "up_names": [], "down_names": []}}


def _tpex_limits(up: int, down: int, day: date, get: Get) -> dict:
    quotes = _rows(_json(get(f"{TPEX}/otc?date={day:%Y/%m/%d}&type=EW&response=json"), day)["tables"][0])
    stocks = [(r["代號"], r["名稱"], r["收盤"], _n(r["漲跌"])) for r in quotes if _is_number(r["漲跌"])]  # 沒成交是 ---，除權息是文字
    # 除權息等沒有漲跌數字的股票，改看收盤時是不是只剩一邊掛單
    unpriced = [r for r in quotes if not _is_number(r["漲跌"]) and _is_ordinary(r["代號"]) and not _empty_quote(r["收盤"])]
    locked = {
        rising: [
            r["名稱"].strip() for r in unpriced
            if (_empty_quote(r[empty]) or r.get(empty_qty, "").strip() == "0")
            and not _empty_quote(r[other]) and r.get(other_qty, "").strip() != "0"
            and _n(r[other]) == _n(r["收盤"])
        ]
        for rising, empty, empty_qty, other, other_qty in (
            (True, "最後賣價", "最後賣量<br>(張數)", "最後買價", "最後買量<br>(張數)"),
            (False, "最後買價", "最後買量<br>(張數)", "最後賣價", "最後賣量<br>(張數)"),
        )
    }
    return _limits(stocks, up, down, locked, "上櫃")


def _is_month(contract: str) -> bool:
    return len(contract) == 6 and contract.isdigit()  # 週契約有 W，價差有 /


def _future_price(day: date, get: Get) -> dict:
    rows = _taifex(get, "futDataDown", day, day, down_type="1", commodity_id="TX")
    traded = [r for r in rows if r["交易時段"] == "一般" and _is_month(r["到期月份(週別)"].strip()) and _n(r["成交量"]) > 0]
    if not traded:
        raise NoData("日盤沒有月契約成交")
    r = min(traded, key=lambda r: r["到期月份(週別)"].strip())
    return {"month": r["到期月份(週別)"].strip(), "price": int(_n(r["收盤價"])), "change": int(_n(r["漲跌價"])),
            "pct": float(_n(r["漲跌%"].rstrip("%")))}


def _future_volume(day: date, get: Get) -> int:
    """近月日盤的單式成交口數。每日行情的成交量含價差和鉅額交易，所以從每筆成交加總；檔案裡買賣各算一次，要除以 2。"""
    with zipfile.ZipFile(io.BytesIO(get(f"{TICKS}/Daily_{day:%Y_%m_%d}.zip"))) as z:
        ticks = csv.reader(io.StringIO(z.read(z.namelist()[0]).decode("cp950", "replace")))
    volume: dict[str, int] = {}
    for t in ticks:
        if (len(t) > 5 and t[1].strip() == "TX" and t[0].strip() == f"{day:%Y%m%d}" and _is_month(t[2].strip())
                and 84500 <= int(t[3]) <= 134500):
            volume[t[2].strip()] = volume.get(t[2].strip(), 0) + int(t[5])
    if not volume:
        raise NoData("檔案裡沒有這一天的日盤")
    return volume[min(volume)] // 2


def _net(rows: list[dict], column: str) -> list[int]:
    net = {r["身份別"]: int(_n(r[column])) for r in rows}
    return [net[i] for i in INVESTORS]


def _future_flows(day: date, get: Get) -> dict:
    """當天買賣的淨口數，加上外資近 60 個交易日的留倉（台指期 + 小台/4 + 微台/20）。"""
    rows = _taifex(get, "futContractsDateDown", day - timedelta(days=115), day, commodityId="")  # 60 個交易日，要留春節和颱風假的餘裕
    weight = {"臺股期貨": 1, "小型臺指期貨": 4, "微型臺指期貨": 20}
    held: dict[str, Decimal] = {}
    for r in rows:
        if r["身份別"] == "外資及陸資" and r["商品名稱"] in weight:
            d = r["日期"].replace("/", "-")
            held[d] = held.get(d, Decimal(0)) + _n(r["多空未平倉口數淨額"]) / weight[r["商品名稱"]]
    today = [r for r in rows if r["商品名稱"] == "臺股期貨" and r["日期"] == f"{day:%Y/%m/%d}"]
    return {"future": _net(today, "多空交易口數淨額"),
            "position": [[d, int(_rounded(held[d], "1"))] for d in sorted(held)[-60:]]}


def _option_flows(day: date, get: Get) -> dict:
    # 查單日沒資料時期交所回網頁而不是 CSV，查一段期間才分得出「還沒公布」和「壞掉」
    rows = _taifex(get, "optContractsDateDown", day - timedelta(days=14), day, commodityId="TXO")
    return {"option": _net([r for r in rows if r["日期"] == f"{day:%Y/%m/%d}" and r["商品名稱"].strip() == "臺指選擇權"], "多空交易口數淨額")}


def collect(day: date, get: Get = net.get) -> tuple[dict, dict[str, Exception]]:
    """回傳日報和失敗的來源。抓不到的項目是 None，不影響其他項目。"""
    failures: dict[str, Exception] = {}
    start = time.monotonic()

    def attempt(name: str, source: Callable, *args):
        try:
            if time.monotonic() - start > TIME_LIMIT:
                raise TimeoutError("前面的來源用完時間了")
            return source(*args, day, get)
        except Exception as e:  # 網站改版、斷線、沒資料，都只影響這一項
            failures[name] = e

    twse = attempt("twse_market", _twse_market) or {}
    tpex = attempt("tpex_market", _tpex_summary) or {}
    if tpex:
        lim = tpex["tpex_limits"]
        if detailed := attempt("tpex_quotes", _tpex_limits, lim["up"], lim["down"]):
            tpex["tpex_limits"] = detailed
    futures = attempt("future_flows", _future_flows) or {}
    report = {
        "date": day.isoformat(),
        "taiex": twse.get("taiex"), "taiex_turnover": attempt("twse_turnover", _turnover, "TSE"),
        "otc": tpex.get("otc"), "otc_turnover": attempt("tpex_turnover", _turnover, "OTC"),
        "future": attempt("future_price", _future_price), "future_volume": attempt("future_volume", _future_volume),
        "flows": {"stock": (attempt("stock_flows", _stock_flows) or {}).get("stock"), "future": futures.get("future"),
                  "option": (attempt("option_flows", _option_flows) or {}).get("option")},
        "position": futures.get("position"),
        "twse_limits": twse.get("twse_limits"), "tpex_limits": tpex.get("tpex_limits"), "ranks": twse.get("ranks"),
    }
    return report, failures


def is_holiday(day: date, get: Get = net.get) -> bool:
    reply = json.loads(get(f"{TWSE}/holidaySchedule/holidaySchedule?response=json&date={day:%Y}0101"))
    # 表裡也列了「開始交易日」和「最後交易日」，那幾天有開市
    return any(r["日期"] == day.isoformat() and "交易日" not in r["名稱"] for r in _rows(reply))
