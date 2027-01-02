"""使っていない機械を、いつ休ませてよいか（docs/design-power-and-handover.md 2.2）。通信も時計も持たない。

機械を傷めるのは、休ませ方（眠り・電源断）より 1 日の回数なので、決まりは回数に付ける。
- 起きてから MIN_UP_S は休ませない（起こしてすぐ眠らせない）。
- 直近 24 時間に自動で休ませた回数が FREE_SLEEPS を超えると、待つ時間を倍々にする（上限 MAX_WAIT_MIN）。DAILY_LIMIT 回で、自動では休ませない。
- 休ませて EARLY_S のうちに起こされた回（早すぎた眠り）も、1 回ごとに倍にする。
- 使用中かを知らせてこない機械（人が画面の前にいるかが分からない）は、司令塔が起こした回だけ休ませる。

記録（log）は古い順の `{"at": 時刻（秒）, "what": "sleep" | "wake" | "up", "by": …}`。sleep の by は auto（自動）・hand（人）。
時計が戻って「未来」になった記録は数えない（app/elapsed.py）。
wake は司令塔が起こした、up は司令塔の知らないうちに起きていた（人が電源を入れた）。置き場は nodes.remember（node_ops）。
"""
from __future__ import annotations

from typing import NamedTuple

from app.elapsed import since

DAY_S = 86400.0
MIN_UP_S = 20 * 60.0
EARLY_S = 10 * 60.0
FREE_SLEEPS = 3            # ここまでは、決めた待ち時間のまま
DAILY_LIMIT = 12           # 12 回 × 365 日 × 10 年 = 4.4 万回。HDD の起動・停止の目安（5 万回）に収める
MAX_WAIT_MIN = 240
LOG_KEEP = 32


class Rest(NamedTuple):
    sleep: bool            # いま休ませてよい
    wait_min: int          # いまの待ち時間（延ばした後）
    left_s: float          # 休ませるまでの残り（休ませないと決めたときは 0）
    count: int             # 直近 24 時間に自動で休ませた回数
    reason: str            # 待ち時間を延ばした・休ませない理由（決めたとおりなら空）


def note(log: list[dict] | None, now: float, what: str, by: str) -> list[dict]:
    """記録を 1 つ足した、新しい並び（古い物は LOG_KEEP 件を残して捨てる）。"""
    return [*_rows(log), {"at": round(float(now), 1), "what": what, "by": by}][-LOG_KEEP:]


def _rows(log: list[dict] | None) -> list[dict]:
    return [row for row in log or [] if isinstance(row, dict) and row.get("what") in ("sleep", "wake", "up") and isinstance(row.get("at"), (int, float))]


def auto_sleeps(log: list[dict] | None, now: float) -> int:
    return sum(1 for row in _rows(log) if row["what"] == "sleep" and row.get("by") == "auto" and since(row["at"], now) < DAY_S)


def today(tries: list[dict] | None, now: float) -> list[dict]:
    """起こそうとした記録 {at, by} のうち、直近 24 時間の物（人が押した回も入る。node_wake が機械の覚え wake_tries に書く。by は頼んだ Add-on。
    起きなかった回には missed が付く: 起きているのを見るまで true、見た後は false）。
    起こしてよいか（placement/wake.py）の上限は、休ませる回数と同じ DAILY_LIMIT。"""
    return [row for row in tries or [] if isinstance(row, dict) and since(row.get("at"), now) < DAY_S]


def early_wakes(log: list[dict] | None, now: float) -> int:
    """自動で休ませて EARLY_S のうちに起きた回数（直近 24 時間）。"""
    rows, count = _rows(log), 0
    for before, after in zip(rows, rows[1:]):
        if before["what"] == "sleep" and before.get("by") == "auto" and after["what"] != "sleep" and since(before["at"], after["at"]) < EARLY_S and since(before["at"], now) < DAY_S:
            count += 1
    return count


def woken_here(log: list[dict] | None) -> bool:
    """いま起きているのは、司令塔が起こしたからか。"""
    last = next((row for row in reversed(_rows(log)) if row["what"] != "sleep"), None)
    return bool(last and last["what"] == "wake")


def wait_minutes(base_min: int, count: int, early: int) -> int:
    doubled = base_min * 2 ** (max(0, count + 1 - FREE_SLEEPS) + early)
    return max(base_min, min(MAX_WAIT_MIN, doubled))


def decide(now: float, *, base_min: int, log: list[dict] | None, idle_s: float, up_s: float, reports_use: bool) -> Rest:
    """now は時刻（秒。記録と同じ時計）。idle_s は使用中の理由が消えてからの秒、up_s は起きているのを見てからの秒。"""
    count, early = auto_sleeps(log, now), early_wakes(log, now)
    wait = wait_minutes(base_min, count, early)
    if not reports_use and not woken_here(log):
        return Rest(False, wait, 0.0, count, "人が起こした機械なので、自動では止めません（使用中かを知らせてこない機械は、この機械が起こした回だけ止めます）")
    if count >= DAILY_LIMIT:
        return Rest(False, wait, 0.0, count, f"この 24 時間に {count} 回止めたので、自動ではもう止めません（機械を傷めないため。手では止められます）")
    reason = "" if wait == base_min else f"この 24 時間に {count} 回止めたので、待つ時間を {wait} 分に延ばしています" if not early else \
        f"止めてすぐ起こされたことが {early} 回あったので、待つ時間を {wait} 分に延ばしています"
    left = max(MIN_UP_S - up_s, wait * 60.0 - idle_s, 0.0)
    return Rest(left <= 0, wait, left, count, reason)
