"""把一份日報變成圖和 Discord 訊息。"""
import json
import math
import re
import time
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import requests
from playwright.sync_api import sync_playwright

SITE = "https://droppey.github.io/tw-market-daily/"
MISSING = "還沒抓到"  # 可能是還沒公布，也可能是網站壞了
MAX_NAMES = 30  # 大跌日可能有幾百檔跌停，Discord 一則訊息最多 4,000 字
WIDTH = 540  # 手機上會縮到約六成，所以圖上的字不能小於 18px

CSS = """
* { box-sizing: border-box; margin: 0; }
body { width: 540px; background: #16181c; color: #f1f3f5; font: 400 19px/1.35 "Noto Sans TC", "Noto Sans CJK TC", "PingFang TC", "Microsoft JhengHei", sans-serif;
       font-variant-numeric: tabular-nums; padding: 24px 28px; }
.up { color: #ff6b6b; } .down { color: #3fbf87; }
.gray, small { color: #a3abb5; font-size: 18px; font-weight: 400; }
.between { display: flex; justify-content: space-between; align-items: baseline; }
.hero { display: flex; align-items: center; gap: 18px; margin: 2px 0 14px; }
.hero b { font-size: 62px; line-height: 1.15; letter-spacing: -0.02em; }
.hero span { font-size: 25px; font-weight: 700; line-height: 1.25; white-space: nowrap; }
.two { display: grid; grid-template-columns: 1fr 1fr; border-top: 1px solid #30353c; }
.two > div { padding: 12px 12px 14px 0; }
.two > div + div { border-left: 1px solid #30353c; padding-left: 20px; }
.two b { display: block; font-size: 30px; line-height: 1.3; }
.two strong { font-size: 20px; }
section { border-top: 1px solid #30353c; padding-top: 14px; }
h2 { font-size: 21px; font-weight: 700; }
table { width: 100%; border-collapse: collapse; margin: 4px 0 10px; }
th { text-align: left; font-weight: 400; white-space: nowrap; }
thead th { color: #a3abb5; font-size: 18px; }
td, thead th + th { text-align: right; }
td { font-size: 21px; font-weight: 700; padding: 4px 0; white-space: nowrap; }
.pos { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: 2px; }
.pos b { display: block; font-size: 34px; line-height: 1.3; }
.pos svg { flex-shrink: 0; }
svg { display: block; overflow: visible; }
"""


def num(x: float, dec: int = 0) -> str:
    return ("+" if x > 0 else "−" if x < 0 else "") + f"{abs(x):,.{dec}f}"


def tone(v: float) -> str:
    return "up" if v > 0 else "down" if v < 0 else ""


def arrow(v: float) -> str:
    return "▲" if v > 0 else "▼" if v < 0 else "－"


def line_chart(y: list[int]) -> str:
    w, h, lo, hi = 210, 74, min(y), max(y)
    pts = [(i / max(len(y) - 1, 1) * (w - 8), 6 + (hi - v) / ((hi - lo) or 1) * (h - 12)) for i, v in enumerate(y)]
    path = "L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
    x, e = pts[-1]
    return f"""<svg width="{w}" height="{h}"><path d="M{path}" fill="none" stroke="#5aa5f7" stroke-width="3" stroke-linejoin="round"/>
      <circle cx="{x}" cy="{e}" r="6" fill="#5aa5f7" stroke="#16181c" stroke-width="3"/></svg>"""


def contracts(v: int) -> str:
    if abs(v) >= 10_000:
        return f"{(Decimal(abs(v)) / Decimal(10_000)).quantize(Decimal('0.1'), ROUND_HALF_UP)} 萬口"
    return f"{abs(v):,} 口"


def side(v: int) -> str:
    return "淨空單" if v < 0 else "淨多單"


def _position(p: list[list] | None) -> str:
    if not p:
        return f'<h2>外資期貨留倉部位</h2><div class="pos"><b>今天{MISSING}</b></div>'
    now, before = p[-1][1], p[-2][1] if len(p) > 1 else None
    if before is None:
        change = ""
    elif now * before < 0:
        change = f"前一天是{side(before)} {contracts(before)}"
    else:
        gap = abs(now) - abs(before)
        change = f"比前一天{'增加' if gap > 0 else '減少'} {abs(gap):,} 口" if gap else "跟前一天一樣"
    return (f'<div class="between"><h2>外資期貨留倉部位</h2><small>近 {len(p)} 日，越低空單越多</small></div>'
            f'<div class="pos"><div><b>{side(now)} {contracts(now)}</b>{change}</div>{line_chart([v for _, v in p])}</div>')


def _small(name: str, quote: dict | None, dec: int, volume: str) -> str:
    if not quote:
        return f'<div><span class="gray">{name}</span><b>{MISSING}</b><small>成交 {volume}</small></div>'
    c = quote["change"]
    return (f'<div><span class="gray">{name}</span><b>{quote["price"]:,.{dec}f}</b>'
            f'<strong class="{tone(c)}">{arrow(c)} {abs(c):,.{dec}f}（{num(quote["pct"], 2)}%）</strong><br><small>成交 {volume}</small></div>')


def _amount(v: float | None, unit: str, dec: int = 0) -> str:
    return MISSING if v is None else f"{v:,.{dec}f} {unit}"


def day_text(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.month}/{d.day}（{'一二三四五六日'[d.weekday()]}）"


def page(r: dict) -> str:
    t, f = r["taiex"], r["future"]
    hero = (f'<b>{t["price"]:,.2f}</b><span class="{tone(t["change"])}">{arrow(t["change"])} {abs(t["change"]):,.2f}<br>{num(t["pct"], 2)}%</span>'
            if t else f"<b>{MISSING}</b>")
    rows = ""
    for name, unit, key in (("股票", "億元", "stock"), ("台指期", "口", "future"), ("台指選", "口", "option")):
        v = r["flows"][key]
        cells = "".join(f'<td class="{tone(x)}">{num(x)}</td>' for x in v) if v else f'<td colspan="3" class="gray">{MISSING}</td>'
        rows += f"<tr><th>{name} <small>{unit}</small></th>{cells}</tr>"
    future = f"台指期 {int(f['month'][4:])} 月" if f else "台指期"
    return f"""<!doctype html><meta charset="utf-8"><style>{CSS}</style>
    <div class="between gray"><span>加權指數　成交 {_amount(r["taiex_turnover"], "億", 2)}</span><span>{day_text(r["date"])}</span></div>
    <div class="hero">{hero}</div>
    <div class="two">{_small(future, f, 0, _amount(r["future_volume"], "口"))}{_small("櫃買指數", r["otc"], 2, _amount(r["otc_turnover"], "億", 2))}</div>
    <section><h2>三大法人買賣超</h2>
      <table><thead><tr><th></th><th>外資</th><th>投信</th><th>自營商</th></tr></thead><tbody>{rows}</tbody></table></section>
    <section>{_position(r["position"])}</section>"""


def draw(report: dict) -> bytes:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        tab = browser.new_page(viewport={"width": WIDTH, "height": 400}, device_scale_factor=2)
        tab.set_content(page(report))
        image = tab.screenshot(full_page=True)
        browser.close()
    return image


def _plain(name: str) -> str:
    return re.sub(r"([\\*_~`|<>\[\]])", r"\\\1", name)  # 例如「國巨*」，不跳脫會變成斜體


def _names(title: str, count: int, names: list[str]) -> str:
    if not count:
        return ""
    if not names:
        return f"\n{title}：名單跟官方家數對不上，不列"
    more = f" 等 {len(names)} 檔" if len(names) > MAX_NAMES else ""
    return f"\n{title}：{'、'.join(map(_plain, names[:MAX_NAMES]))}{more}"


def _limits(market: str, x: dict | None, with_names: bool) -> str:
    if not x:
        return f"**{market}漲跌停**　{MISSING}"
    text = f"**{market}　漲停 {x['up']} 家、跌停 {x['down']} 家**"
    return text + _names("漲停", x["up"], x["up_names"]) + _names("跌停", x["down"], x["down_names"]) if with_names else text


def message(r: dict) -> dict:
    """Discord Components V2：一個容器，裡面依序是圖、漲跌停、排行、來源。"""
    def text(s: str) -> dict:
        return {"type": 10, "content": s}

    t = r["taiex"]
    if r["ranks"]:
        ranks = "\n".join(f"**{title}前五名**\n" + "　".join(f"{_plain(n)}（不比價）" if v is None else f"{arrow(v)} {_plain(n)}" for n, v in r["ranks"][key])
                          for title, key in (("成交值", "value"), ("成交量", "volume")))
    else:
        ranks = f"**成交排行**　{MISSING}"
    alt = f"{day_text(r['date'])}台股日報。" + (f"加權指數 {t['price']:,.2f}，{num(t['pct'], 2)}%。" if t else "") + "；".join(
        f"{name}：" + "、".join(f"{who} {num(x)} {unit}" for who, x in zip(("外資", "投信", "自營商"), r["flows"][key]))
        for name, unit, key in (("股票", "億元", "stock"), ("台指期", "口", "future"), ("台指選", "口", "option")) if r["flows"][key])
    color = 0x8D96A2 if not t or not t["change"] else 0xFF6B6B if t["change"] > 0 else 0x3FBF87
    return {"username": "台股日報", "flags": 1 << 15, "allowed_mentions": {"parse": []},
            "attachments": [{"id": 0, "filename": "daily.png", "description": alt}],
            "components": [{"type": 17, "accent_color": color, "components": [
                {"type": 12, "items": [{"media": {"url": "attachment://daily.png"}, "description": alt}]},
                text(_limits("上市", r["twse_limits"], True) + "\n\n" + _limits("上櫃", r["tpex_limits"], False)),
                {"type": 14}, text(ranks), {"type": 14},
                text(f"-# [完整日報](<{SITE}?d={r['date']}>)　資料來源：證交所、櫃買中心、期交所　{r['time']}")]}]}


def alert(text: str) -> dict:
    return {"username": "台股日報", "content": text, "allowed_mentions": {"parse": []}}


def _retry_after(r, fallback: float) -> float:
    headers = getattr(r, "headers", None) or {}
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return fallback
    try:
        sec = float(raw)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(sec) or sec < 0:
        return fallback
    return min(sec, 60.0)


def send(url: str, payload: dict, image: bytes | None) -> None:
    files = {"payload_json": (None, json.dumps(payload), "application/json")}
    if image:
        files["files[0]"] = ("daily.png", image, "image/png")
    for wait in (5, 20, 0):
        delay = wait
        try:
            r = requests.post(url, params={"wait": "true", "with_components": "true"}, files=files, timeout=30)
            if r.ok:
                return
            problem = f"Discord 回應 {r.status_code}"
            if r.status_code == 429:
                if wait:
                    delay = _retry_after(r, wait)
            elif r.status_code < 500:
                break
        except requests.ReadTimeout:
            problem = "ReadTimeout"
            break  # 可能已經送到了，馬上重送會變成好幾則
        except requests.RequestException as e:
            problem = type(e).__name__  # 例外的訊息裡有 webhook 網址，不能印
        if delay:
            time.sleep(delay)
    raise RuntimeError(f"推播失敗：{problem}")
