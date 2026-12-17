"""每次排程執行一次：決定現在要推、要等，還是要警告。

uv run python -m daily.run             正式執行，需要環境變數 DISCORD_WEBHOOK
uv run python -m daily.run --dry-run   只把圖存成 card.png
"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from daily import card, sources

DATA = Path(__file__).parent.parent / "site" / "data"
LAST_CALL = 22  # 幾點以後不再等，有多少推多少


def now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)


def target_day(t: datetime) -> date:
    return (t - timedelta(hours=6)).date()  # 排程拖過半夜，還是前一天的日報


def decide(t: datetime, day: date, failures: dict[str, Exception]) -> str:
    if not failures:
        return "push"
    if t < datetime(day.year, day.month, day.day, LAST_CALL):
        return "wait"
    if "twse_market" not in failures:
        return "push"
    if all(isinstance(failures.get(k), sources.NoData) for k in ("twse_market", "tpex_market", "future_price")):
        return "closed"  # 三個交易所都說今天沒資料：颱風假
    return "alert"


def holiday(day: date) -> bool:
    try:
        return sources.is_holiday(day)
    except Exception as e:  # 查不到就照常往下跑，真的休市時 decide 也判斷得出來
        print(f"休市表抓不到：{e!r}")
        return False


def save(report: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    index = DATA / "index.json"
    days = json.loads(index.read_text(encoding="utf-8")) if index.exists() else []
    (DATA / f"{report['date']}.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")  # 先寫內容，目錄才不會指到不存在的檔
    index.write_text(json.dumps(sorted({*days, report["date"]}, reverse=True)), encoding="utf-8")


def main(args: list[str]) -> int:
    dry = "--dry-run" in args
    t = now()
    day = target_day(t)
    print(f"現在 {t:%m/%d %H:%M}，要做 {day} 的日報")
    if not dry:
        if (DATA / f"{day}.json").exists():
            print("已經推過")
            return 0
        if holiday(day):
            print("休市")
            return 0

    report, failures = sources.collect(day)
    report["time"] = f"{t:%H:%M}"
    for name, e in failures.items():
        print(f"缺 {name}：{e!r}"[:300])
    action = decide(t, day, failures)
    print(f"決定：{action}")

    if dry:
        Path("card.png").write_bytes(card.draw(report))
        return 0
    if action == "alert":
        card.send(os.environ["DISCORD_WEBHOOK"], card.alert(f"{card.day_text(report['date'])}的日報抓不到資料，加權指數還沒抓到。"), None)
        return 1
    if action == "push":
        card.send(os.environ["DISCORD_WEBHOOK"], card.message(report), card.draw(report))
        save(report)
        if out := os.environ.get("GITHUB_OUTPUT"):
            with open(out, "a", encoding="utf-8") as f:
                f.write(f"pushed=true\nday={report['date']}\n")
                if broken := [k for k, e in failures.items() if not isinstance(e, sources.NoData)]:
                    f.write(f"broken={' '.join(broken)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
