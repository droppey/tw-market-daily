import functools
import http.server
import json
import shutil
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

SITE = Path(__file__).parent.parent / "site"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        yield b
        b.close()


@pytest.fixture
def site(browser, tmp_path, report):
    """本機網站，有完整的 12/14 和缺資料的 12/11。visit(路徑) 回傳分頁，並確認沒有 console 錯誤。"""
    shutil.copy(SITE / "index.html", tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    partial = report | {"date": "2026-12-11", "position": None, "tpex_limits": None, "ranks": None, "otc": None, "future_volume": None,
                        "flows": report["flows"] | {"option": None}}
    report["ranks"]["value"][0] = ["台積電", None]
    report["twse_limits"]["up_names"][0] = "<img src=x onerror=alert(1)>"
    for r in (report, partial):
        (data / f"{r['date']}.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    (data / "index.json").write_text('["2026-12-14", "2026-12-11"]')

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    errors, pages = [], []

    def visit(path="", width=390):
        page = browser.new_page(viewport={"width": width, "height": 800})
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "favicon" not in m.location.get("url", "") else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://127.0.0.1:{server.server_port}/{path}")
        page.wait_for_selector("main[data-ready]")
        pages.append(page)
        return page

    visit.data, visit.errors = data, errors
    yield visit
    for p in pages:
        p.close()
    server.shutdown()


def test_latest_day(site):
    text = site().inner_text("main")
    for s in ("37,028.17", "6,153.70 億", "62,657 口", "−5,094", "9.1 萬口", "減少 5,615 口", "力旺", "成交量前五名", "12/14", "台積電（不比價）"):
        assert s in text, s
    assert "<img src=x" in text  # 名稱當成純文字，不會變成標籤
    assert site.errors == []


def test_change_day(site):
    page = site()
    page.focus("select")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("location.search === '?d=2026-12-11' && document.querySelector('main').dataset.ready === '2026-12-11'")
    assert page.inner_text("main").count("還沒抓到") >= 5
    assert "null" not in page.inner_text("main") and "undefined" not in page.inner_text("main")
    page.go_back()
    page.wait_for_function("document.querySelector('main').dataset.ready === '2026-12-14'")
    assert site("?d=2026-12-11").input_value("select") == "2026-12-11"
    assert site.errors == []


def test_unknown_day_and_empty_site(site):
    assert "沒有這一天的日報" in site("?d=2020-01-01").inner_text("main")
    assert "沒有這一天的日報" in site("?d=../../x").inner_text("main")
    assert "剛推播" in site("?d=2026-12-15").inner_text("main")  # 比最新一天還新：網頁還沒更新完
    assert "淨空單" in site("?d=").inner_text("main")  # 空的 d 等於最新一天
    (site.data / "index.json").write_text("[]")
    assert "還沒有日報" in site().inner_text("main")
    assert site.errors == []
    (site.data / "index.json").unlink()
    assert "讀不到" in site().inner_text("main")


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_no_sideways_scroll(site, width):
    assert site(width=width).evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_position_edge_cases(site, report):
    empty = report | {"date": "2026-12-10", "position": []}
    one_day = report | {"date": "2026-12-09", "position": [["2026-12-14", -90643]]}
    for r in (empty, one_day):
        (site.data / f"{r['date']}.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    (site.data / "index.json").write_text('["2026-12-14", "2026-12-11", "2026-12-10", "2026-12-09"]')

    page = site("?d=2026-12-10")
    assert "還沒抓到" in page.inner_text("main")
    assert page.locator("main svg").count() == 0

    page = site("?d=2026-12-09")
    assert "淨空單 9.1 萬口" in page.inner_text("main")
    assert page.locator("main svg circle").count() == 1
    assert page.locator("main svg path").count() == 0
    assert site.errors == []
