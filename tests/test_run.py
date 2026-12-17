import json
from datetime import date, datetime

import pytest

from daily import run
from daily.sources import NoData

DAY = date(2026, 12, 14)
EARLY, LATE = datetime(2026, 12, 14, 16, 17), datetime(2026, 12, 14, 22, 17)
CLOSED = {k: NoData() for k in ("twse_market", "tpex_market", "future_price", "stock_flows")}


def test_target_day():
    assert run.target_day(datetime(2026, 12, 15, 0, 30)) == DAY
    assert run.target_day(datetime(2026, 12, 15, 15, 47)) == date(2026, 12, 15)


@pytest.mark.parametrize("now, failures, want", [
    (EARLY, {}, "push"),
    (EARLY, {"option_flows": NoData()}, "wait"),
    (EARLY, CLOSED, "wait"),
    (LATE, {"option_flows": NoData()}, "push"),
    (datetime(2026, 12, 15, 0, 30), {"option_flows": NoData()}, "push"),  # 排程拖過半夜
    (LATE, CLOSED, "closed"),
    (LATE, CLOSED | {"tpex_market": ConnectionResetError()}, "alert"),  # 有一個是斷線，不能當成休市
    (LATE, {"twse_market": NoData()}, "alert"),
])
def test_decide(now, failures, want):
    assert run.decide(now, DAY, failures) == want


@pytest.fixture
def world(monkeypatch, tmp_path, report):
    """假的世界：events 記下發生的事。改 w 的欄位可以換情境。"""
    class W:
        events, failures, now, holiday, send_error = [], {}, EARLY, False, None
    w = W()
    w.events = []
    w.data = tmp_path / "data"

    def holiday(day):
        if isinstance(w.holiday, Exception):
            raise w.holiday
        return w.holiday

    def send(url, payload, image):
        if w.send_error:
            raise w.send_error
        assert not list(w.data.glob("2*.json"))  # 先推播，再存檔
        w.events.append("card" if image else payload["content"])

    monkeypatch.setattr(run, "DATA", w.data)
    monkeypatch.setattr(run, "now", lambda: w.now)
    monkeypatch.setattr(run.sources, "is_holiday", holiday)
    monkeypatch.setattr(run.sources, "collect", lambda day: (w.events.append("collect"), ({k: v for k, v in report.items() if k != "time"}, w.failures))[1])
    monkeypatch.setattr(run.card, "draw", lambda r: b"png")
    monkeypatch.setattr(run.card, "send", send)
    monkeypatch.setenv("DISCORD_WEBHOOK", "https://discord.example/x")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    w.out = tmp_path / "out"
    return w


def test_push_then_save(world):
    world.data.mkdir()
    (world.data / "index.json").write_text('["2026-12-11"]')
    assert run.main([]) == 0
    assert world.events == ["collect", "card"]
    saved = json.loads((world.data / "2026-12-14.json").read_text(encoding="utf-8"))
    assert saved["time"] == "16:17" and saved["future_volume"] == 62657
    assert json.loads((world.data / "index.json").read_text()) == ["2026-12-14", "2026-12-11"]
    assert "pushed=true" in world.out.read_text()


def test_already_pushed(world):
    run.main([])
    world.events.clear()
    assert run.main([]) == 0
    assert world.events == []


def test_failed_push_saves_nothing(world):
    world.send_error = RuntimeError("推播失敗：Discord 回應 503")
    with pytest.raises(RuntimeError):
        run.main([])
    assert not (world.data / "2026-12-14.json").exists() and not world.out.exists()


def test_wait_and_closed_stay_silent(world):
    world.failures = CLOSED
    assert run.main([]) == 0
    world.now = LATE
    assert run.main([]) == 0
    assert world.events == ["collect", "collect"] and not world.out.exists()


def test_broken_source_is_reported_after_saving(world):
    """不是還沒公布，而是壞掉：照推照存，但排程最後要標成失敗，才會有人知道。"""
    world.failures, world.now = {"option_flows": ValueError()}, LATE
    assert run.main([]) == 0
    assert world.events == ["collect", "card"]
    assert world.out.read_text().splitlines() == ["pushed=true", "day=2026-12-14", "broken=option_flows"]


def test_late_source_is_not_broken(world):
    world.failures, world.now = {"option_flows": NoData()}, LATE
    run.main([])
    assert "broken" not in world.out.read_text()


def test_alert(world):
    world.failures, world.now = {"twse_market": ConnectionResetError()}, LATE
    assert run.main([]) == 1
    assert world.events == ["collect", "12/14（一）的日報抓不到資料，加權指數還沒抓到。"]
    assert not (world.data / "2026-12-14.json").exists()


def test_holiday_is_skipped(world):
    world.holiday = True
    assert run.main([]) == 0 and world.events == []


def test_holiday_lookup_failure(world):
    world.holiday = ConnectionResetError()
    assert run.main([]) == 0 and world.events == ["collect", "card"]


def test_dry_run_sends_and_saves_nothing(world, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DISCORD_WEBHOOK")
    world.failures = {"option_flows": NoData()}
    assert run.main(["--dry-run"]) == 0
    assert world.events == ["collect"] and (tmp_path / "card.png").read_bytes() == b"png"
    assert not world.data.exists() and not world.out.exists()
