"""寝ている機械を起こしてよいか（表 1 つ。約束は docs/design-one-computer.md の 3.1）。

起こす道（会話と割り当ての AI・重い仕事の裏起こし・コマンドと試験・Nexarch のチーム・借りた Add-on・Add-on の頼み・予約・控えの写し）は、全部 judge に聞く。
judge は通信も時計も持たない。機械の様子は facts が集める。実際に起こすのは models_mgmt/node_wake.py。

| だれの頼みか | 起こすか（設定を選んだ後） |
|---|---|
| PERSON 人が待っている | 設定「休んでいる機械」（prefs.wake）。機械ごとの「この機械は自動で起こさない」（keep_asleep）なら聞く |
| BOOKED 予約で動くコマンドと Add-on・控えの写し | 起こす（設定でも keep_asleep でも止めない） |
| ADDON Add-on の頼み | 機械ごとの許し（auto_wake）。Add-on 1 つで 1 日 ADDON_LIMIT 回まで（人の頼みの分を使い切らない） |
| BACKGROUND 背景 | 起こさない |
| HAND 人が「起こす」を押した | いつも起こす |

- ゲームをする機械と、まだ分からない機械は、HAND のほかでは起こさない。
- 回数は機械ごとに 1 日 policy.DAILY_LIMIT 回の 1 本。どの道で起こした回も数え、HAND だけは止めない。
- 設定を選ぶまでは、道（way）ごとに前の版のとおり（_before）。回数だけは、はじめからこの 1 本。
"""
from __future__ import annotations

import time
from typing import Any, NamedTuple

from app.models_mgmt import node_wake, node_words, nodes
from app.placement import prefs
from app.power import policy

PERSON, BOOKED, ADDON, BACKGROUND, HAND = "person", "booked", "addon", "background", "hand"
LLM, HEAVY, WORK, BORROW, WANT = "llm", "heavy", "work", "borrow", "want"      # 道: 会話と割り当ての AI / 重い仕事の裏起こし / コマンド・試験・チームを選ぶ / 決まった相手に頼む / Add-on の頼み

ADDON_LIMIT = 4                        # Add-on 1 つが、全部の機械を合わせて 1 日に起こせる回数


class Facts(NamedTuple):
    """機械 1 台の、起こしてよいかに効く事。"""
    wakeable: bool = True              # 起こす設定がある
    waking: bool = False               # いま起こしている
    failing: bool = False              # さっき起こせなかったので、控えている
    games: bool | None = False         # ゲームをする機械か（None = まだ分からない）
    auto: bool = False                 # 機械ごとの「寝ていたら自動で起こす」
    kept: bool = False                 # 機械ごとの「この機械は自動で起こさない」
    count: int = 0                     # この 24 時間に起こそうとした回数
    asked: int = 0                     # そのうち、この Add-on の頼み（全部の機械の合計）


class Answer(NamedTuple):
    ok: bool
    code: str = ""                     # 起こさない訳（node_words.NO_WAKE の鍵）
    ask: bool = False                  # 人に聞いて、よければ起こせる

    @property
    def text(self) -> str:
        return node_words.NO_WAKE.get(self.code, "").format(limit=policy.DAILY_LIMIT, addon=ADDON_LIMIT)


def facts(node: dict[str, Any], by: str = "") -> Facts:
    """by は頼んだ Add-on（空なら、Add-on の頼みではない）。"""
    now = time.time()
    power = nodes.normalize_power(None, node.get("power"))
    return Facts(nodes.can_wake(power), node_wake.is_waking(node["id"]), node_wake.backing_off(node["id"]), nodes.games(node),
                 power["auto_wake"], power["keep_asleep"], len(policy.today(node.get("wake_tries"), now)),
                 sum(row.get("by") == by for one in nodes.list_nodes() for row in policy.today(one.get("wake_tries"), now)) if by else 0)


def judge(one: Facts, who: str, want: str | None, way: str = WORK, *, named: bool = False, allowed: bool = True) -> Answer:
    """want は prefs.wake()（選んでいなければ None）。named（人がこの機械を選んだ）と allowed（種類ごとの「起こしてよい」）は、選ぶ前だけに効く。"""
    if not one.wakeable:
        return Answer(False, "unwakeable")
    if who == HAND:
        return Answer(True)
    code = _before(one, who, way, named, allowed) if want is None else "" if one.waking and who != BACKGROUND else _now(one, who, want)
    if not code and not one.waking:                # もう起こしている機械を待つのは、起こす回に数えない
        code = "limit" if one.count >= policy.DAILY_LIMIT else "addon" if who == ADDON and one.asked >= ADDON_LIMIT else "failed" if one.failing else ""
    return Answer(not code, code, who == PERSON and (code == "limit" if want is None else want != "never" and code in ("ask", "kept", "games", "unsure", "limit")))


def _now(one: Facts, who: str, want: str) -> str:
    if who == BACKGROUND:
        return "background"
    if one.games is not False:
        return "games" if one.games else "unsure"
    if who == BOOKED:
        return ""
    if one.kept:
        return "kept"
    if who == ADDON:
        return "" if one.auto else "off"
    return {"ask": "ask", "never": "never"}.get(want, "")


def _before(one: Facts, who: str, way: str, named: bool, allowed: bool) -> str:
    """設定を選ぶ前の決まり。"""
    gaming = "" if one.games is False else "games" if one.games else "unsure"
    if way == BORROW:
        return ""
    if not allowed:
        return "never"
    if way == WORK:
        return "" if named or one.auto else gaming
    if who == BACKGROUND:
        return "background"
    if gaming == "games" and way in (HEAVY, WANT) or gaming == "unsure" and way == WANT and not named:
        return gaming
    return "" if one.auto else "off"


def ask(node: dict[str, Any], who: str, way: str = WORK, *, named: bool = False, by: str = "") -> Answer:
    """機械 1 台について、いまの設定で聞く。by は頼んだ Add-on。"""
    return judge(facts(node, by), who, prefs.wake(), way, named=named)


def note(node: dict[str, Any]) -> str:
    """休んでいる機械の様子と、人が使うとどうなるかの一言（モデルの一覧・ホーム・早見表）。"""
    answer = ask(node, PERSON, LLM)
    then = f"{node_words.WAKES}（{node_wake.seconds_text(node)}）" if answer.ok else node_words.ASKS if answer.code == "ask" else answer.text
    return node_words.say(node_words.rest(node, nodes.state(node["id"]).answered_at), then)
